"""Minimal, prelude-free Buck2 rules for building Gecko from moz.build data."""

MozObjectsInfo = provider(fields = ["objects"])

def _srcs_impl(ctx):
    return [DefaultInfo(default_outputs = ctx.attrs.srcs)]

moz_srcs = rule(
    impl = _srcs_impl,
    attrs = {"srcs": attrs.list(attrs.source(), default = [])},
)

def _exports_impl(ctx):
    d = ctx.actions.symlinked_dir("include", ctx.attrs.files)
    return [DefaultInfo(default_output = d)]

moz_exports = rule(
    impl = _exports_impl,
    attrs = {"files": attrs.dict(attrs.string(), attrs.source())},
)

def _stem(name):
    i = name.rfind(".")
    return name[:i] if i > 0 else name

def _objects_impl(ctx):
    headers = []
    for h in ctx.attrs.headers:
        headers.extend(h[DefaultInfo].default_outputs)
    dist = ctx.attrs.dist_include[DefaultInfo].default_outputs[0]
    objects = {}
    for src, flags in ctx.attrs.srcs.items():
        stem = _stem(src.basename)
        tag = ctx.actions.artifact_tag()
        obj = ctx.actions.declare_output(stem + ".o")
        dep = ctx.actions.declare_output(stem + ".d")
        if src.extension == ".c":
            compiler = ctx.attrs.cc
        elif src.extension in (".S", ".s"):
            compiler = ctx.attrs.as_
        else:
            compiler = ctx.attrs.cxx
        cmd = cmd_args(
            "python3",
            ctx.attrs.wrapper,
            tag.tag_artifacts(dep.as_output()),
            "--",
            compiler,
        )
        for f in flags:
            if f == "-I@DIST_INCLUDE@":
                cmd.add(cmd_args(tag.tag_artifacts(dist), format = "-I{}"))
            else:
                cmd.add(f)
        cmd.add("-c", src, "-o", obj.as_output())
        cmd.add(cmd_args(hidden = [
            tag.tag_artifacts(cmd_args(headers)),
            ctx.attrs.extra_inputs,
        ]))
        ctx.actions.run(
            cmd,
            category = "cxx_compile",
            identifier = src.short_path,
            dep_files = {"headers": tag},
        )
        objects[obj.basename] = obj
    return [
        DefaultInfo(default_outputs = objects.values()),
        MozObjectsInfo(objects = objects),
    ]

moz_objects = rule(
    impl = _objects_impl,
    attrs = {
        "cc": attrs.list(attrs.string()),
        "cxx": attrs.list(attrs.string()),
        "as_": attrs.list(attrs.string()),
        "srcs": attrs.dict(attrs.source(), attrs.list(attrs.string())),
        "headers": attrs.list(attrs.dep(), default = []),
        "dist_include": attrs.dep(default = "//:dist_include"),
        "extra_inputs": attrs.list(attrs.source(), default = []),
        "wrapper": attrs.source(),
    },
)

def _pick(objects):
    return [dep[MozObjectsInfo].objects[name] for dep, name in objects]

def _archive_impl(ctx):
    out = ctx.actions.declare_output(ctx.label.name[2:])
    objs = _pick(ctx.attrs.objects)
    argsfile = ctx.actions.write("objs.list", cmd_args(objs))
    cmd = cmd_args(ctx.attrs.ar, "crs", out.as_output(), cmd_args(argsfile, format = "@{}"))
    cmd.add(cmd_args(hidden = objs))
    ctx.actions.run(cmd, category = "archive")
    return [DefaultInfo(default_output = out)]

moz_archive = rule(
    impl = _archive_impl,
    attrs = {
        "ar": attrs.list(attrs.string()),
        "objects": attrs.list(attrs.tuple(attrs.dep(), attrs.string())),
    },
)

def _program_impl(ctx):
    out = ctx.actions.declare_output(ctx.label.name)
    objs = _pick(ctx.attrs.objects)
    argsfile = ctx.actions.write("objs.list", cmd_args(objs))
    libs = cmd_args()
    for v in ctx.attrs.libs:
        if v.startswith("$dep:"):
            libs.add(ctx.attrs.lib_deps[int(v[5:])][DefaultInfo].default_outputs)
        elif v.startswith("$src:"):
            libs.add(ctx.attrs.lib_srcs[int(v[5:])])
        else:
            libs.add(v)
    cmd = cmd_args(ctx.attrs.linker, "-o", out.as_output(), ctx.attrs.pre_flags)
    cmd.add(cmd_args(argsfile, format = "-Wl,@{}"))
    for f in ctx.attrs.post_flags:
        if f == "@LIBS@":
            cmd.add(libs)
        else:
            cmd.add(f)
    cmd.add(cmd_args(hidden = objs))
    ctx.actions.run(cmd, category = "link")
    return [DefaultInfo(default_output = out), RunInfo(args = cmd_args(out))]

moz_program = rule(
    impl = _program_impl,
    attrs = {
        "linker": attrs.list(attrs.string()),
        "pre_flags": attrs.list(attrs.string()),
        "post_flags": attrs.list(attrs.string()),
        "objects": attrs.list(attrs.tuple(attrs.dep(), attrs.string())),
        "libs": attrs.list(attrs.string()),
        "lib_deps": attrs.list(attrs.dep(), default = []),
        "lib_srcs": attrs.list(attrs.source(), default = []),
    },
)

def _test_impl(ctx):
    binary = ctx.attrs.binary[DefaultInfo].default_outputs[0]
    cmd = cmd_args(ctx.attrs.runner, binary, ctx.attrs.args, hidden = ctx.attrs.inputs)
    return [
        DefaultInfo(),
        ExternalRunnerTestInfo(
            type = "custom",
            command = [cmd],
            labels = ctx.attrs.labels,
        ),
    ]

moz_test = rule(
    impl = _test_impl,
    attrs = {
        "binary": attrs.dep(),
        "runner": attrs.list(attrs.string(), default = []),
        "args": attrs.list(attrs.string(), default = []),
        "inputs": attrs.list(attrs.source(), default = []),
        "labels": attrs.list(attrs.string(), default = []),
    },
)

_NAME_CHARS = {c: True for c in ",.=-/~@!+_".elems()}

def _target_name(path):
    out = ""
    for c in path.elems():
        out += c if c.isalnum() or c in _NAME_CHARS else "_"
    return out

def moz_test_files(prefix, base, files, support, binary, runner, common, labels):
    """One moz_test per test file, run alone.

    `base` is the directory the runner takes test paths relative to. `support`
    lists the shell.js/browser.js/directives.txt files that apply to every test
    below their directory.
    """
    support = {s: True for s in support}
    for f in files:
        rel = f[len(base) + 1:]
        parts = rel.split("/")
        inputs = [f]
        for i in range(len(parts)):
            d = "/".join([base] + parts[:i])
            for name in ("shell.js", "browser.js", "directives.txt"):
                p = d + "/" + name
                if p in support and p != f:
                    inputs.append(p)
        moz_test(
            name = prefix + _target_name(rel),
            binary = binary,
            runner = runner,
            args = [rel],
            inputs = inputs + common,
            labels = labels + ["file"],
        )
