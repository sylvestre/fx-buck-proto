#!/bin/bash
# Compare Make (mach build binaries) and Buck2 on the same objdir and scenarios.
set -u
export LC_NUMERIC=C
cd "$(dirname "$0")/../.."
export MOZCONFIG=$PWD/artifacts/buck2-proto/mozconfig
OBJ=obj-buck2-proto-js
B2=${BUCK2:-$HOME/.mozbuild/buck2/buck2}
OUT=artifacts/buck2-proto/bench
mkdir -p $OUT
RES=$OUT/results.tsv
: > $RES

now() { date +%s.%N; }

run_make() {
  local label=$1
  touch $OUT/marker
  sleep 1
  local t0=$(now)
  ./mach build binaries > $OUT/make-$label.log 2>&1
  local rc=$?
  local t1=$(now)
  local n=$(find $OBJ -name '*.o' -newer $OUT/marker -not -path "$OBJ/x86_64-unknown-linux-gnu/*" | wc -l)
  printf "make\t%s\t%.2f\t%s\trc=%s\n" "$label" "$(echo "$t1 - $t0" | bc)" "$n" "$rc" >> $RES
}

run_buck() {
  local label=$1
  local t0=$(now)
  $B2 build //: > $OUT/buck-$label.log 2>&1
  local rc=$?
  local t1=$(now)
  local n=$(grep -o 'Commands: [0-9]*' $OUT/buck-$label.log | tail -1 | cut -d' ' -f2)
  printf "buck2\t%s\t%.2f\t%s\trc=%s\n" "$label" "$(echo "$t1 - $t0" | bc)" "${n:-0}" "$rc" >> $RES
}

edit() { cp "$1" "$OUT/$(basename "$1").orig"; printf '\n// buck2-proto bench edit\n' >> "$1"; }
restore() { cp "$OUT/$(basename "$1").orig" "$1"; }

# Cold: remove C/C++ outputs for Make, wipe buck-out for Buck2.
find $OBJ -name '*.o' -not -path "$OBJ/x86_64-unknown-linux-gnu/*" -not -name 'conftest*' -delete
rm -f $OBJ/js/src/build/libjs_static.a $OBJ/build/pure_virtual/libpure_virtual.a
run_make cold
$B2 clean > /dev/null 2>&1
$B2 targets //: > /dev/null 2>&1
run_buck cold

run_make noop
run_buck noop

touch mfbt/Assertions.h
run_make touch-Assertions.h
run_buck touch-Assertions.h

for f in js/src/vm/JSContext.h js/src/jit/CacheIRCompiler.h js/src/builtin/Array.cpp; do
  b=$(basename $f)
  edit $f
  run_make edit-$b
  run_buck edit-$b
  restore $f
  run_make revert-$b
  run_buck revert-$b
done

column -t $RES
