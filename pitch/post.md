# Building SpiderMonkey with Buck2, straight from moz.build

*Draft for dev-platform / Firefox Discourse.*

Whether Firefox should move to a modern build system like Bazel or Buck2
comes up regularly. Instead of debating it in the abstract, we built a
prototype. It builds the SpiderMonkey shell and its tests with Buck2, from our
existing `moz.build` files, and we measured it against Make on the same
machine.

## How it works

The prototype is a new mozbuild backend. It reads the same frontend data the
Make backend uses: per-file compile flags, `EXPORTS`, and which objects and
libraries each program links. From that it writes a single Buck2 build file.
The rules that turn that file into compile, archive, link and test commands
are 198 lines of Starlark. We don't use Meta's prelude or any third-party rules.

For a standalone debug SpiderMonkey build, that gives 696 C/C++/asm units, 2
static libraries and 65 programs: `js`, `jsapi-tests`, `gdb-tests` and the mfbt
unit tests. `dist/include` is rebuilt from `EXPORTS`, and comes out with exactly
the same 651 headers as Make's. The resulting `js` shell passes all 1,539
`basic` jit-tests.

## What we measured

On a 16-core machine with no sccache, against `./mach build binaries`:

| Scenario | Make | Buck2 |
|---|---|---|
| Cold build (compile and link) | 73.3 s | 78.4 s |
| No-op rebuild | 5.2 s | 1.7 s |
| `touch mfbt/Assertions.h`, no content change | 66.1 s | 1.7 s |
| Edit `js/src/vm/JSContext.h` | 64.2 s | 63.1 s |
| Edit `js/src/builtin/Array.cpp` | 8.0 s | 5.4 s |

The edit rows are the mean of the edit run and the revert run.

The pattern is clear. When you really change code, both systems spend their
time in the compiler and take about as long. When you don't, Buck2 does
nothing at all: it decides what to rebuild from file contents, not dates. A
header that only had its date changed cost Make 233 recompiles and cost Buck2
none. That's what happens on every branch switch and rebase.

The cold build is about 5 s slower with Buck2. Switching its hashing from SHA-1
to BLAKE3 already recovered 10 s. We haven't profiled the rest yet; the main suspect is
our compiler wrapper, a Python script.

## Which tests does a change affect?

Because tests are targets that depend on the binary they run, the graph can go
backwards: from changed files to the tests that can see them. There are
suite-level targets (one per jit-test or jstests directory, plus `jsapi-tests`
and the mfbt unit tests) and one target per test file, 65,462 in total, which
load in 0.05 s on a warm daemon.

- A changed test file selects only its own target. A changed test262 file ran
  in 0.3 s, against 15.5 s for its 771-file directory.
- A source file selects its compile unit, then everything that links it.
- A header selects the units whose compiler dep files from the last build
  include it. `mfbt/SplayTree.h` selects 1 target, where matching headers by
  directory globs selects all 290.
- Inputs of generated files (`builtin/*.js` for the self-hosted code) and Rust
  sources follow the files they feed. Build files select everything.

Over the last 100 SpiderMonkey commits, the 9 that only touched tests ran 1 to 4
files each. Most engine commits still select every suite that runs `js` (228 of
290 targets): a single shell binary means a code change can affect any JS test.
Getting below that needs coverage data, which this graph could carry but doesn't
yet.

## The part we didn't expect: diagnostics

Two problems came up while building the prototype. Each one took a single
command to diagnose:

- The cold build was slower than expected. `buck2 log critical-path` showed
  the compile on the critical path did 4.5 s of work but spent 76 s waiting
  for a free slot. That's a throughput issue, not one slow file.
  `buck2 log what-ran` gave the exact command to rerun that compile alone,
  which confirmed it.
- At first, header edits weren't rebuilding anything. `buck2 audit dep-files`
  showed that no `js/src` header was tracked as an input. That led straight to
  the cause: Buck2's `glob()` doesn't support brace patterns.

We have no equivalent for Make today.

## What it doesn't do yet

- Rust (`libjsrust.a`) and generated sources still come from Make's objdir.
  They are the hard part, and the next thing to do.
- No shared libraries yet, so `libmozjs.so` isn't built.
- Build commands still refer to the compiler and sysroot by their absolute
  path under the user's home directory, so build results can't be shared
  between machines yet. A shared cache across CI and developers is the biggest
  potential win, and it isn't measured.
- Buck2 keeps its view of what's up to date in the daemon's memory. By
  default, restarting the daemon costs a full rebuild (79.6 s here); with the
  opt-in `buck2.sqlite_dep_file_state` setting, a restart with no changes costs
  5.9 s. The no-op numbers above assume a running daemon.
- The Buck2 daemon uses 360 MB of memory (1 GB at peak), and the default file
  watcher couldn't cope with our tree, so it needs watchman.

## What about distros?

Buck2 isn't packaged by Debian, Fedora or most other distributions; Bazel is,
but often in old versions. Our idea is to vendor Buck2's crates and have
`mach build` build it first, the way we already vendor our Rust dependencies.
That's feasible but not free: Buck2 pulls in about 600 crates we don't already
vendor, it depends on prebuilt `protoc` binaries that would have to go, and we'd
need a snapshot that builds with our minimum Rust version. Firefox already
builds `mozglue_static` and `qcms` with `RUSTC_BOOTSTRAP`, so that part has a
precedent.

In any case Buck2 would run next to Make, as one more backend. Make stays the
default, and keeps serving distros and ESR, until Buck2 proves itself.

## Next steps

- Rust per crate, generated files and shared libraries in Buck2.
- A full desktop build.
- A shared cache, measured against sccache.
- Test selection on try, compared with what `mach try auto` picks today.

Feedback very welcome, especially from people who have fought the build system
on Windows, macOS or Android.
