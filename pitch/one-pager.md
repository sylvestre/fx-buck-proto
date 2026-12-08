# Buck2 for Firefox: a working prototype

**Ask:** [TODO: staffing and duration] to take the prototype from SpiderMonkey
to a full desktop build, with Rust in the graph and a shared cache, then decide
with real numbers.

## What we built

A new mozbuild backend writes Buck2 build files straight from our existing
`moz.build` files. Nothing in the tree has to be rewritten by hand.

- **Small:** 198 lines of Starlark rules and a 505-line generator, with no Meta
  prelude and no third-party rules.
- **Real scope:** the SpiderMonkey shell and its tests, which is 696 C/C++/asm
  units, 2 static libraries and 65 programs. `dist/include` is rebuilt from
  `EXPORTS` with exactly the same 651 headers as Make's.
- **Tests in the graph:** 290 suite-level targets plus one per test file (65,462),
  each depending on the binary it runs.
- **Correct:** the Buck2-built `js` shell passes all 1,539 `basic` jit-tests.

## What it showed

Same machine, same objdir, 16 cores, no sccache.

| | Make | Buck2 |
|---|---|---|
| Cold build | 73.3 s | 78.4 s |
| No-op rebuild | 5.2 s | **1.7 s** (0.04 s on an unchanged tree) |
| A header touched but not changed | 66.1 s (233 objects) | **1.7 s (0 commands)** |
| A widely used header edited | 64.2 s | 63.1 s |

**Buck2 skips the work that shouldn't happen.** It decides what to rebuild from
file contents, not dates, so branch switches, rebases and `git checkout` stop
causing rebuilds. Real edits cost the same in both, because the compiler is the
bottleneck.

**It explains itself.** `critical-path`, `what-ran` and `audit dep-files`
diagnosed a slow cold build and a dependency bug in minutes. Make has nothing
comparable.

**It knows which tests a change can break.** A test file selects only itself; a
header selects the units that really included it in the last build. A changed
test262 file runs in 0.3 s instead of 15.5 s for its directory, and
`mfbt/SplayTree.h` selects 1 test target instead of 290. Over the last 100
SpiderMonkey commits, test-only commits run 1 to 4 files; engine changes still
run every suite that uses `js`.

## What we could get next (not yet measured)

- **One cache for CI and every developer** through the remote-execution
  protocol, so reverts, bisects and fresh checkouts stop recompiling.
- **Rust and C++ in a single graph**, instead of cargo as a black box.
- **Debug, opt and cross builds side by side**, without separate objdirs.

## Honest costs

- The no-op and touch numbers assume the Buck2 daemon is running. By
  default, restarting it (reboot, crash, `buck2 kill`) costs a full rebuild
  (79.6 s). With the opt-in `buck2.sqlite_dep_file_state` setting, a restart
  with no changes costs 5.9 s instead.
- The daemon uses 360 MB of memory, peaking at 1 GB. `buck-out` was 4.3 GB,
  against 3.1 GB for Make's objdir.
- Cold builds are about 5 s slower today.
- Distros don't ship Buck2. The plan is to vendor it and have `mach build`
  bootstrap it, which needs a lagging snapshot that builds with our minimum
  Rust (1.95) under `RUSTC_BOOTSTRAP`. Firefox already does this for
  `mozglue_static` and `qcms`. The prebuilt `protoc` binaries Buck2 depends on
  would have to be replaced.
- The prototype still takes Rust and generated files from Make. Those are the
  hard parts, and the next phase is about them.

## Why it's low-risk

Buck2 runs **next to** Make, as one more mozbuild backend. Make stays the
default and keeps serving distros until Buck2 has earned its place.
