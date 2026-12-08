# Buck2 diagnostics used in the SpiderMonkey prototype

Three Buck2 commands that answered questions Make cannot. Full outputs are next
to this file. Buck2 version: `2026-11-30-18eb3682be53`.

## 1. `buck2 log critical-path`: why was the cold build slow?

```
buck2 log critical-path --format readable \
  buck-out/v2/log/20261208-095532_build_d8b44047-a2c5-4fd0-a343-4f63e3456131_events.pb.zst
```

Full output: `critical-path.txt`. Excerpt from the cold build with BLAKE3 hashing
(78.4 s wall time; durations in microseconds):

```
 start_offset      total    waiting       user  potential kind name category identifier
       472546   76412236               4503744     990269 action root//:o_obj_buck2_proto_js_js_src_builtin_temporal cxx_compile .../Unified_cpp_builtin_temporal0.cpp
     76886830     685936                309180     685936 action root//:a_libjs_static.a archive
     77573142     759445                477150      43674 action root//:js link
     78332776       7343                  7343       7343 materialization root//:js js
```

What it shows: the compile on the critical path starts 0.5 s into the build, but
it stays "running" for 76.4 s while doing only 4.5 s of work (`user`). The rest
is waiting for a free local slot. So the cold build is limited by throughput
across 16 cores, not by one slow file. The archive and the final link add about
1.4 s.

The earlier cold build with the default SHA-1 hashing (88.9 s) had the same
shape on `Unified_cpp_js_src_vm12.cpp` (80.2 s total, 6.5 s of work), plus a
6.4 s materialization step for `js` at the end. With BLAKE3 that step takes
7 ms. That log was deleted by `buck2 clean`, so only these figures remain.

## 2. `buck2 log what-ran`: rerun one compile on its own

```
buck2 log what-ran buck-out/v2/log/20261208-095532_build_d8b44047-a2c5-4fd0-a343-4f63e3456131_events.pb.zst
```

Full output: `what-ran-all.txt` (all 763 commands of the build);
`what-ran-vm12.txt` is the line for one unit. Each line is the exact command
Buck2 ran, with its working directory and environment, ready to paste into a
shell:

```
build  root//:o_obj_buck2_proto_js_js_src_vm (cxx_compile obj-buck2-proto-js/js/src/vm/Unified_cpp_js_src_vm12.cpp)  local
  env -C "$(buck2 root --kind project)" -- 'TMPDIR=...' ... python3 artifacts/buck2-proto/rules/cc_wrapper.py
  buck-out/.../Unified_cpp_js_src_vm12.d -- /home/sylvestre/.mozbuild/clang/bin/clang++ --sysroot ... -c
  obj-buck2-proto-js/js/src/vm/Unified_cpp_js_src_vm12.cpp -o ...
```

What it gave: running that compile alone on an idle machine took 4.5 s,
against 80 s inside the cold build. That confirmed the queueing diagnosis from
the critical path.

## 3. `buck2 audit dep-files`: which headers did a unit really use?

```
buck2 audit dep-files //:o_obj_buck2_proto_js_js_src_jit cxx_compile \
  obj-buck2-proto-js/js/src/jit/Unified_cpp_js_src_jit1.cpp
```

Full output: `audit-dep-files-jit1.txt`. Each line is an input of the action
and its tag. `untagged` inputs are always inputs; `headers` inputs only rebuild
the unit if they appear in its dep file:

```
untagged  artifacts/buck2-proto/rules/cc_wrapper.py
untagged  config/gcc_hidden.h
untagged  obj-buck2-proto-js/js/src/jit/Unified_cpp_js_src_jit1.cpp
headers   buck-out/v2/art/root/__dist_include__/.../include/mozilla/Assertions.h
...
headers   js/src/jit/BaselineCacheIRCompiler.h
headers   js/src/jit/CacheIRCompiler.h
```

What it found: after the first benchmark, editing `CacheIRCompiler.h` rebuilt
nothing in Buck2. The audit of this unit listed 475 headers, all through
`dist/include`, and no `js/src` header at all. That pointed at the header
groups: Buck2's `glob()` does not support `{h,hpp,...}` brace patterns, so
every per-directory header group was empty. With one pattern per extension
the same audit lists 921 headers, including `js/src/jit/CacheIRCompiler.h`,
and the edit rebuilds the 9 expected units.
