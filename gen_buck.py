"""Generate a Buck2 build (BUCK.moz + .buckconfig) from moz.build data.

Prototype: compiles every C/C++ unit of the configured tree, rebuilds
dist/include from EXPORTS and links the requested programs. Generated
sources and Rust static libraries are taken from the objdir as prebuilt.

Usage: ./mach python artifacts/buck2-proto/gen_buck.py <objdir> [program...]
"""

import io
import json
import os
import sys
from collections import defaultdict

import mozpack.path as mozpath

from mozbuild.backend.configenvironment import ConfigEnvironment
from mozbuild.compilation.database import CompileDBBackend
from mozbuild.frontend.data import (
    BaseRustLibrary,
    Exports,
    GeneratedFile,
    Linkable,
    ObjDirPath,
    Program,
    SimpleProgram,
    Sources,
    StaticLibrary,
)
from mozbuild.frontend.emitter import TreeMetadataEmitter
from mozbuild.frontend.reader import BuildReader
from mozbuild.util import expand_variables

HERE = os.path.dirname(os.path.abspath(__file__))
HDR_EXTS = "h,hh,hpp,hxx,inc,inl,ipp,tcc,def,tbl,msg,c,cc,cpp,cxx,S,s"
DIST_INCLUDE = "@DIST_INCLUDE@"


class Collector(CompileDBBackend):
    def _init(self):
        super()._init()
        self.linkables = []
        self.exports = []
        self.db_json = None
        self.asm = []
        self.generated = []
        self.dry_run = True

    def consume_object(self, obj):
        if isinstance(obj, Linkable):
            self.linkables.append(obj)
        elif isinstance(obj, Exports):
            self.exports.append(obj)
        elif isinstance(obj, GeneratedFile):
            self.generated.append(obj)
        elif isinstance(obj, Sources) and obj.canonical_suffix == ".S":
            self.asm += [(obj.objdir, f) for f in obj.files]
        return super().consume_object(obj) or True

    def _write_file(self, path=None, fh=None, readmode="r"):
        if path == self._outputfile_path():
            return _Capture(self)
        return super()._write_file(path, fh, readmode)

    def _outputfile_path(self):
        return "<buck2-proto-compile-db>"


class _Capture(io.StringIO):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def __exit__(self, *a):
        self.owner.db_json = json.loads(self.getvalue())
        return super().__exit__(*a)


def main():
    objdir = os.path.abspath(sys.argv[1])
    programs = set(sys.argv[2:]) or {"js"}
    env = ConfigEnvironment.from_config_status(mozpath.join(objdir, "config.status"))
    root = env.topsrcdir
    assert objdir.startswith(root + "/"), "objdir must be inside the source tree"
    reldist = mozpath.relpath(mozpath.join(objdir, "dist", "include"), root)

    reader = BuildReader(env)
    emitter = TreeMetadataEmitter(env)
    backend = Collector(env)
    backend.consume(emitter.emit(reader.read_topsrcdir()))

    def rel(p):
        p = mozpath.normpath(p)
        if p == root:
            return "."
        if p.startswith(root + "/"):
            return p[len(root) + 1 :]
        return None

    def rewrite(flags):
        out = []
        it = iter(flags)
        for a in it:
            if a.startswith("-I") and len(a) > 2:
                r = rel(a[2:])
                if r == reldist:
                    out.append("-I" + DIST_INCLUDE)
                    continue
                out.append("-I" + r if r is not None else a)
            elif a == "-include":
                f = next(it)
                r = rel(f)
                out += ["-include", r if r is not None else f]
            else:
                out.append(a.replace(root + "/", ""))
        return out

    cc = env.substs["CC"]
    cxx = env.substs["CXX"]

    # Compile units, keyed by the object path Make would produce.
    units = {}
    for e in backend.db_json:
        args = e["arguments"]
        if any(a.startswith("-x") and len(a) > 2 for a in args):
            continue
        src = next(
            (a for a in args if mozpath.join(e["directory"], a) == e["file"]), None
        )
        if src is None:
            continue
        src_abs = mozpath.join(e["directory"], src)
        compiler = cc if src_abs.endswith(".c") else cxx
        assert args[: len(compiler)] == compiler, (args[:4], compiler)
        rest = args[len(compiler) :]
        assert rest[:3] == ["-o", "/dev/null", "-c"]
        rest = [a for a in rest[3:] if a not in ("-ferror-limit=0", src)]
        obj = mozpath.join(e["directory"], mozpath.splitext(mozpath.basename(src_abs))[0] + ".o")
        units[obj] = (e["directory"], src_abs, rewrite(rest))

    variables = {
        "DIST": mozpath.join(env.topobjdir, "dist"),
        "DEPTH": env.topobjdir,
        "topsrcdir": root,
        "topobjdir": env.topobjdir,
    }
    for d, f in backend.asm:
        f = str(f)
        local = backend._local_flags[d]
        flags = [expand_variables(a, variables) for a in local.get("COMPUTED_SFLAGS", [])]
        obj = mozpath.join(d, mozpath.splitext(mozpath.basename(f))[0] + ".o")
        units[obj] = (d, f if os.path.isabs(f) else mozpath.join(d, f), rewrite(flags))

    all_progs = [
        l
        for l in backend.linkables
        if isinstance(l, (Program, SimpleProgram)) and l.KIND == "target"
    ]
    if "ALL" in programs:
        progs = all_progs
    else:
        progs = [p for p in all_progs if p.program in programs]
        missing = programs - {p.program for p in progs}
        if missing:
            sys.exit(f"programs not found: {missing}")

    needed_objs = set()
    archives = {}
    prebuilt = {}
    plan = []
    for p in progs:
        objs, shared, os_libs, static_libs = backend._expand_libs(p)
        if shared:
            print(f"skipping {p.program}: links shared libraries {shared}")
            continue
        needed_objs |= set(objs)
        libs = []
        for l in static_libs:
            if isinstance(l, str):
                libs.append(("flag", l))
            elif isinstance(l, BaseRustLibrary):
                libs.append(("prebuilt", rel(l.import_path.full_path)))
                prebuilt[rel(l.import_path.full_path)] = [rel(l.srcdir) + "/", "third_party/rust/"]
            else:
                lobjs = backend._expand_libs(l)[0]
                needed_objs |= set(lobjs)
                archives[l.lib_name] = lobjs
                libs.append(("archive", l.lib_name))
        plan.append((p, objs, libs, os_libs))

    uncovered = sorted(o for o in needed_objs if o not in units)
    if uncovered:
        sys.exit("objects without a compile command:\n  " + "\n  ".join(uncovered))

    by_dir = defaultdict(list)
    for o in sorted(needed_objs):
        by_dir[units[o][0]].append(o)

    def unified_members(src):
        if not mozpath.basename(src).startswith("Unified_"):
            return []
        members = []
        with open(src) as fh:
            for line in fh:
                if line.startswith('#include "'):
                    members.append(
                        rel(mozpath.join(mozpath.dirname(src), line.split('"')[1]))
                    )
        return members

    flag_sets = {}

    def flag_ref(flags):
        key = tuple(flags)
        if key not in flag_sets:
            flag_sets[key] = f"F{len(flag_sets)}"
        return flag_sets[key]

    hdr_dirs = set()
    out = []
    obj_target = {}
    srcdir_of = {}
    for l in backend.linkables:
        srcdir_of[l.objdir] = l.srcdir
    unit_map = {}
    for d, objs in sorted(by_dir.items()):
        for o in objs:
            _, src, flags = units[o]
            rsrc = rel(src)
            name = "u_" + sanitize(rsrc)
            dirs = set()
            if d in srcdir_of and rel(srcdir_of[d]):
                dirs.add(rel(srcdir_of[d]))
            dirs.add(mozpath.dirname(rsrc))
            for a in flags:
                if a.startswith("-I") and a != "-I" + DIST_INCLUDE and not os.path.isabs(a[2:]):
                    dirs.add(mozpath.normpath(a[2:]))
            dirs.discard(".")
            hdr_dirs |= dirs
            obj_target[o] = (name, mozpath.basename(o))
            members = unified_members(src)
            unit_map[name] = {"src": rsrc, "members": members}
            extra = json.dumps(["config/gcc_hidden.h"] + members)
            if src.endswith(".S"):
                extra += f' + glob(["{rel(srcdir_of[d])}/*.dat"])'
            out.append(
                f'moz_objects(name = "{name}", srcs = {{"{rsrc}": {flag_ref(flags)}}},\n'
                + "    headers = [" + ", ".join(f'":{hdr_name(x)}"' for x in sorted(dirs)) + "],\n"
                + f"    extra_inputs = {extra},\n"
                + ")\n"
            )

    for name, lobjs in sorted(archives.items()):
        out.append(
            f'moz_archive(name = "a_{name}", objects = [\n'
            + "".join(f'        (":{obj_target[o][0]}", "{obj_target[o][1]}"),\n' for o in lobjs)
            + "])\n"
        )

    for p, objs, libs, os_libs in plan:
        local = backend._local_flags[p.objdir]

        def lf(var):
            return rewrite(expand_variables(" ".join(local.get(var, [])), variables).split())

        pre = lf("COMPUTED_CXX_LDFLAGS" if p.cxx_link else "COMPUTED_C_LDFLAGS")
        post = (
            lf("COMPUTED_LDFLAGS")
            + ["@LIBS@"]
            + lf("COMPUTED_PROGRAM_LDFLAGS")
            + env.substs.get("MOZ_PROGRAM_LDFLAGS", [])
            + list(os_libs)
        )
        lib_entries, lib_deps, lib_srcs = [], [], []
        for kind, v in libs:
            if kind == "archive":
                lib_entries.append(f"$dep:{len(lib_deps)}")
                lib_deps.append(f":a_{v}")
            elif kind == "prebuilt":
                lib_entries.append(f"$src:{len(lib_srcs)}")
                lib_srcs.append(v)
            else:
                lib_entries.append(v)
        out.append(
            f'moz_program(name = "{p.program}",\n'
            f"    linker = {json.dumps(cxx if p.cxx_link else cc)},\n"
            f"    pre_flags = {json.dumps(pre)},\n"
            f"    post_flags = {json.dumps(post)},\n"
            "    objects = [\n"
            + "".join(f'        (":{obj_target[o][0]}", "{obj_target[o][1]}"),\n' for o in objs)
            + "    ],\n"
            f"    libs = {json.dumps(lib_entries)},\n"
            f"    lib_deps = {json.dumps(lib_deps)},\n"
            f"    lib_srcs = {json.dumps(lib_srcs)},\n"
            ")\n"
        )

    xul_info = "{}:{}:{}".format(
        env.substs.get("TARGET_XPCOM_ABI", ""),
        env.substs.get("OS_TARGET", ""),
        "true" if env.substs.get("MOZ_DEBUG") else "false",
    )
    tests = gen_tests(root, [p for p, *_ in plan], out, xul_info)

    # dist/include from EXPORTS.
    exports = {}
    skipped = []
    for e in backend.exports:
        for path, files in e.files.walk():
            for f in files:
                if "*" in f:
                    skipped.append(str(f))
                    continue
                dest = mozpath.join(path, f.target_basename)
                src = rel(f.full_path)
                if src is None:
                    skipped.append(f.full_path)
                    continue
                exports[dest] = src
    out.append(
        'moz_exports(name = "dist_include", files = {\n'
        + "".join(f'    "{k}": "{v}",\n' for k, v in sorted(exports.items()))
        + "})\n"
    )

    for d in sorted(hdr_dirs):
        out.append(
            f'moz_srcs(name = "{hdr_name(d)}", srcs = glob({json.dumps([f"{d}/**/*.{e}" for e in HDR_EXTS.split(",")])}))\n'
        )

    head = [
        "# Generated by artifacts/buck2-proto/gen_buck.py. Do not edit.\n",
        'load("//artifacts/buck2-proto/rules:moz.bzl", "moz_archive", "moz_exports", "moz_objects", "moz_program", "moz_srcs", "moz_test", "moz_test_files")\n',
        f"CC = {json.dumps(cc)}\n",
        f"CXX = {json.dumps(cxx)}\n",
        f"AR = {json.dumps(as_list(env.substs['AR']))}\n",
        f"AS = {json.dumps(as_list(env.substs['AS']))}\n",
    ]
    for key, name in flag_sets.items():
        head.append(f"{name} = {json.dumps(list(key))}\n")
    body = "".join(head) + "\n" + "\n".join(out)
    body = body.replace("moz_objects(", "moz_objects(cc = CC, cxx = CXX, as_ = AS, wrapper = \"artifacts/buck2-proto/rules/cc_wrapper.py\", ").replace(
        "moz_archive(", "moz_archive(ar = AR, "
    )
    with open(mozpath.join(root, "BUCK.moz"), "w") as fh:
        fh.write(body)
    with open(mozpath.join(HERE, "graph-map.json"), "w") as fh:
        json.dump(
            {
                "exports": exports,
                "units": unit_map,
                "tests": tests,
                "generated": generated_map(backend, rel),
                "prebuilt": prebuilt,
            },
            fh,
            indent=1,
        )

    ignore = [".git", ".jj", "obj-x86_64-pc-linux-gnu"]
    ignore += [
        d
        for d in os.listdir(root)
        if d.startswith("obj-") and mozpath.join(root, d) != objdir and d not in ignore
    ]
    with open(mozpath.join(root, ".buckconfig"), "w") as fh:
        fh.write(
            "[cells]\nroot = .\n\n[buildfile]\nname = BUCK.moz\n\n"
            f"[project]\nignore = {', '.join(ignore)}\n\n"
            "[buck2]\nfile_watcher = watchman\ndigest_algorithms = BLAKE3\nsqlite_dep_file_state = true\n"
        )
    open(mozpath.join(root, ".buckroot"), "a").close()

    print(
        f"{len(needed_objs)} objects in {len(by_dir)} directories, "
        f"{len(archives)} archives, {len(plan)} programs, {len(exports)} exports, "
        f"{len(hdr_dirs)} header dirs, {len(flag_sets)} distinct flag sets, "
        f"{len(tests)} test targets"
    )
    if skipped:
        print(f"skipped {len(skipped)} exports: {skipped[:5]}")


def as_list(v):
    return v if isinstance(v, list) else v.split()


JIT_TEST = "js/src/jit-test"
JSTESTS = "js/src/tests"


def gen_tests(root, progs, out, xul_info):
    """Emit moz_test targets for SpiderMonkey test suites; return their names."""
    names = []

    def emit(name, binary, runner=(), args=(), inputs=None, labels=()):
        names.append(name)
        out.append(
            f'moz_test(name = "{name}", binary = ":{binary}",\n'
            f"    runner = {json.dumps(list(runner))},\n"
            f"    args = {json.dumps(list(args))},\n"
            f"    inputs = {inputs or '[]'},\n"
            f"    labels = {json.dumps(list(labels))},\n"
            ")\n"
        )

    built = {p.program for p in progs}
    for p in progs:
        if getattr(p, "is_unit_test", False):
            emit(f"cppunit_{sanitize(p.program)}", p.program, labels=["cppunit"])
    if "jsapi-tests" in built:
        emit("jsapitests", "jsapi-tests", labels=["jsapi-tests"])
    if "js" not in built:
        return names

    def g(*patterns):
        return "glob(" + json.dumps(list(patterns)) + ")"

    jit_common = g(f"{JIT_TEST}/lib/**", f"{JIT_TEST}/etc/**", f"{JIT_TEST}/modules/**",
                   f"{JSTESTS}/lib/**") + f' + ["{JIT_TEST}/jit_test.py"]'
    jit_runner = ["python3", f"{JIT_TEST}/jit_test.py", "--no-progress", "-j", "4"]
    tests_dir = mozpath.join(root, JIT_TEST, "tests")
    loose = []
    for entry in sorted(os.listdir(tests_dir)):
        if os.path.isdir(mozpath.join(tests_dir, entry)):
            emit(f"jittest_{sanitize(entry)}", "js", jit_runner, [entry],
                 g(f"{JIT_TEST}/tests/{entry}/**") + " + " + jit_common, ["jit-test"])
        elif entry.endswith(".js"):
            loose.append(entry)
    if loose:
        emit("jittest__toplevel", "js", jit_runner, loose,
             json.dumps([f"{JIT_TEST}/tests/{f}" for f in loose]) + " + " + jit_common,
             ["jit-test"])

    js_common = g(f"{JSTESTS}/lib/**", f"{JSTESTS}/*.js", f"{JSTESTS}/*.py",
                  f"{JSTESTS}/jstests.list")
    js_runner = ["python3", f"{JSTESTS}/jstests.py", "--no-progress", "-j", "4",
                 "--xul-info", xul_info]

    def jstest_dirs():
        for suite, split in (("non262", ()), ("test262", ("built-ins", "language"))):
            base = mozpath.join(root, JSTESTS, suite)
            for d in sorted(os.listdir(base)):
                if not os.path.isdir(mozpath.join(base, d)):
                    continue
                if d in split:
                    for sub in sorted(os.listdir(mozpath.join(base, d))):
                        if os.path.isdir(mozpath.join(base, d, sub)):
                            yield f"{suite}/{d}/{sub}"
                else:
                    yield f"{suite}/{d}"

    for path in jstest_dirs():
        ancestors = []
        parts = path.split("/")
        for i in range(1, len(parts)):
            a = "/".join(parts[:i])
            ancestors += [f"{JSTESTS}/{a}/*.js", f"{JSTESTS}/{a}/jstests.list"]
        emit(f"jstests_{sanitize(path)}", "js", js_runner, [path],
             g(f"{JSTESTS}/{path}/**", *ancestors) + " + " + js_common,
             ["jstests"])
    out.append(
        'moz_test_files(prefix = "jittestfile_", base = "%s/tests",\n'
        '    files = glob(["%s/tests/**/*.js"]),\n'
        '    support = glob(["%s/tests/**/directives.txt"]),\n'
        '    binary = ":js", runner = %s,\n'
        '    common = %s, labels = ["jit-test"])\n'
        % (JIT_TEST, JIT_TEST, JIT_TEST, json.dumps(jit_runner), jit_common)
    )
    out.append(
        'moz_test_files(prefix = "jstestfile_", base = "%s",\n'
        '    files = glob(["%s/non262/**/*.js", "%s/non262/**/*.mjs", "%s/test262/**/*.js", "%s/test262/**/*.mjs"],\n'
        '        exclude = ["**/shell.js", "**/browser.js", "**/*_FIXTURE.js", "**/*_FIXTURE.mjs"]),\n'
        '    support = glob(["%s/**/shell.js", "%s/**/browser.js"]),\n'
        '    binary = ":js", runner = %s,\n'
        '    common = %s + glob(["%s/*/jstests.list"]), labels = ["jstests"])\n'
        % (JSTESTS, JSTESTS, JSTESTS, JSTESTS, JSTESTS, JSTESTS, JSTESTS,
           json.dumps(js_runner), js_common, JSTESTS)
    )
    return names


def generated_map(backend, rel):
    """Map each generated file to the files it is generated from."""
    out = {}
    for g in backend.generated:
        srcs = [rel(str(getattr(i, "full_path", i))) for i in g.inputs]
        srcs.append(rel(g.script.split(":")[0]))
        srcs += [rel(str(getattr(d, "full_path", d))) for d in g.extra_deps]
        for o in g.outputs:
            out[rel(mozpath.join(g.objdir, o))] = sorted(s for s in srcs if s)
    return out


def sanitize(p):
    return p.replace("/", "_").replace("-", "_").replace(".", "_")


def hdr_name(d):
    return "h_" + sanitize(d)


if __name__ == "__main__":
    main()
