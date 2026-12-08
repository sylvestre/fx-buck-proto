# Buck2 prototype for SpiderMonkey

Builds the SpiderMonkey shell and its tests with Buck2, from the existing
`moz.build` files, and selects the tests a change can affect.

This directory is its own git repository, checked out as
`artifacts/buck2-proto` inside a Firefox tree (Firefox ignores `artifacts/`).
It has to be a real directory there: Buck2 does not follow symlinks that lead
out of the project, so a symlinked checkout fails to load `rules/moz.bzl`.

## Files

| File | Role |
|---|---|
| `mozconfig` | Standalone debug SpiderMonkey, objdir `obj-buck2-proto-js` |
| `gen_buck.py` | mozbuild backend: writes `BUCK.moz`, `.buckconfig`, `.buckroot` and `graph-map.json` |
| `rules/moz.bzl` | Starlark rules: `moz_objects`, `moz_archive`, `moz_program`, `moz_exports`, `moz_test`, `moz_test_files` |
| `rules/cc_wrapper.py` | Runs the compiler with `-MD` and turns the result into a Buck2 dep file |
| `affected_tests.py` | Lists, and optionally runs, the tests a set of changed files can affect |
| `bench.sh` | Make vs Buck2 benchmark; results in `bench/results.tsv` |
| `diag/` | Outputs of `critical-path`, `what-ran` and `audit dep-files` |
| `pitch/` | One-pager, slides and blog post draft |

## Setup

All commands run from the top of the source tree.

Buck2 is not packaged by distros. The prototype used the 2026-12-01 release
binary in `~/.mozbuild/buck2/buck2` (`gh release download 2026-12-01 -R facebook/buck2`); set `BUCK2` to use another one, and put it on `PATH` for the commands below. Watchman is
required, the default file watcher does not cope with the Firefox tree.

```sh
# 1. Configure and build once with Make: Rust and generated files still come from there.
MOZCONFIG=$PWD/artifacts/buck2-proto/mozconfig ./mach build

# 2. Generate the Buck2 files from the mozbuild frontend.
MOZCONFIG=$PWD/artifacts/buck2-proto/mozconfig \
  ./mach python artifacts/buck2-proto/gen_buck.py obj-buck2-proto-js ALL
```

Rerun step 2 after any `moz.build` change.

## Building

```sh
buck2 build //:js                  # the shell
buck2 build //:jsapi-tests         # any program, by name
buck2 build //:                    # everything
buck2 build //:js --show-output    # print where the binary is
```

## Running tests

```sh
buck2 test //:jittest_basic                                       # one jit-test directory
buck2 test //:jstests_test262/language/module-code               # one jstests directory
buck2 test //:jstestfile_test262/language/module-code/eval-export-dflt-cls-named-semi.js
buck2 test //:jittestfile_basic/bug1001090-1.js                  # one file
buck2 test //:jsapitests //:cppunit_TestUtf8
buck2 uquery "kind(moz_test, //:)"                                # list directory and unit targets
```

Target families:

| Prefix | Granularity | Count |
|---|---|---|
| `cppunit_` | one mfbt/mozglue unit test program | 62 |
| `jsapitests` | the `jsapi-tests` program | 1 |
| `jittest_` | one `jit-test/tests` directory | 67 |
| `jstests_` | one `non262`/`test262` directory | 160 |
| `jittestfile_` | one jit-test file | 9,643 |
| `jstestfile_` | one jstests file | 55,819 |

## Selecting tests for a change

```sh
python3 artifacts/buck2-proto/affected_tests.py js/src/builtin/Array.cpp
python3 artifacts/buck2-proto/affected_tests.py --git HEAD~1..HEAD
python3 artifacts/buck2-proto/affected_tests.py --git HEAD~1..HEAD --run   # and run them
python3 artifacts/buck2-proto/affected_tests.py --compare mfbt/Assertions.h  # vs graph globs alone
python3 artifacts/buck2-proto/affected_tests.py --history 100               # evaluate recent commits
```

How a file is resolved:

- a test file: its own per-file target;
- a source file: the compile unit that owns it, then every test that depends on it;
- a header: the compile units whose dep files from the last build include it, directly or through `dist/include`;
- a generated-file input (for example `builtin/*.js` for `selfhosted.out.h`) or Rust code: the outputs it feeds;
- a build file (`moz.build`, `*.configure`, `Cargo.toml`, `build/`, `config/`): every test.

Header resolution reads the `.d` files under `buck-out`, so it needs one
successful build and does not survive `buck2 clean`.

## Diagnostics

```sh
buck2 log critical-path --format readable   # what bounded the last build
buck2 log what-ran                          # every command, ready to rerun
buck2 audit dep-files //:u_obj_buck2_proto_js_js_src_vm_Unified_cpp_js_src_vm12_cpp cxx_compile \
  obj-buck2-proto-js/js/src/vm/Unified_cpp_js_src_vm12.cpp     # headers a unit really used
```

## Benchmark

```sh
artifacts/buck2-proto/bench.sh
```

Runs cold, no-op, `touch` and edit scenarios with `./mach build binaries` and
with Buck2, and appends to `bench/results.tsv`.

## Known limits

- Rust (`libjsrust.a`) and generated sources are taken prebuilt from Make's objdir.
- No shared libraries, so no `libmozjs.so` and no `gdb-tests`.
- Commands use absolute toolchain paths under `~/.mozbuild`, so results can't be shared between machines.
- `buck2 test` doesn't cache test results: the same target reruns every time.
- Without the daemon, up-to-date state is partly lost; `sqlite_dep_file_state` keeps no-op restarts at about 6 s.
