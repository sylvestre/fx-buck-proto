"""List the SpiderMonkey test targets a set of changed files can affect.

Sources and test files are resolved through the Buck2 target graph. Headers
are resolved through the dep files of the last build, which record what each
compile unit really included.

Usage:
  affected_tests.py [--compare] [--list] [--run] FILE...
  affected_tests.py [--compare] [--run] --git REV_OR_RANGE
  affected_tests.py --history N
"""

import argparse
import glob
import json
import os
import subprocess
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
BUCK2 = os.environ.get("BUCK2", os.path.expanduser("~/.mozbuild/buck2/buck2"))
SM_PATHS = ["js/src", "js/public", "mfbt", "mozglue", "memory", "intl/components"]
BUILD_FILES = ("moz.build", ".mozbuild", ".configure", "Cargo.toml", "Cargo.lock")
BUILD_DIRS = ("build/", "config/", "python/mozbuild/", "artifacts/buck2-proto/")


def query(q):
    out = subprocess.run(
        [BUCK2, "uquery", q], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return {l.strip().split("//:")[1] for l in out.splitlines() if l.startswith("root//:")}


FILE_TESTS = ("jittestfile_", "jstestfile_")
FILE_TEST_BASES = (("js/src/jit-test/tests/", "jittestfile_"), ("js/src/tests/", "jstestfile_"))
NAME_CHARS = set(",.=-/~@!+_")


def own_file_test(path):
    """The per-file test target that runs `path` itself, if it would have one."""
    for base, prefix in FILE_TEST_BASES:
        if path.startswith(base):
            rel = path[len(base) :]
            return prefix + "".join(c if c.isalnum() or c in NAME_CHARS else "_" for c in rel)
    return None


def owners_by_file(files):
    out = subprocess.run(
        [BUCK2, "uquery", "kind('moz_objects|moz_test|moz_program', owner(%s))", *files, "--json"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out) if out.strip() else {}
    if len(files) == 1 and isinstance(data, list):
        data = {files[0]: data}
    return {f: {t.split("//:")[1] for t in targets} for f, targets in data.items()}


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


class Selector:
    def __init__(self):
        gmap = json.load(open(os.path.join(HERE, "graph-map.json")))
        self.all_tests = set(gmap["tests"])
        self.exported_as = {}
        for dest, src in gmap["exports"].items():
            self.exported_as.setdefault(src, []).append(dest)
        self.generated_from = {}
        for out, srcs in gmap["generated"].items():
            for src in srcs:
                self.generated_from.setdefault(src, set()).add(out)
        self.prebuilt = gmap["prebuilt"]
        self.users = {}
        self.dist_users = {}
        pattern = os.path.join(ROOT, "buck-out/v2/art/root/__u_*__/**/*.d")
        for d in glob.glob(pattern, recursive=True):
            target = d.split("/__")[1].rsplit("__", 1)[0]
            with open(d) as fh:
                for line in fh:
                    path = line.strip()
                    self.users.setdefault(path, set()).add(target)
                    if "/__dist_include__/" in path:
                        dest = path.split("/include/", 1)[1]
                        self.dist_users.setdefault(dest, set()).add(target)

    def expand(self, files):
        """Add the generated files and prebuilt libraries the changed files feed."""
        todo, seen = list(files), set()
        while todo:
            f = todo.pop()
            if f in seen:
                continue
            seen.add(f)
            todo += self.generated_from.get(f, ())
            for lib, prefixes in self.prebuilt.items():
                if f.startswith(tuple(prefixes)):
                    todo.append(lib)
        return seen

    @staticmethod
    def touches_build_system(files):
        return any(f.endswith(BUILD_FILES) or f.startswith(BUILD_DIRS) for f in files)

    def seeds(self, files):
        """Return (targets to expand through rdeps, per-file tests to run as is)."""
        files = [f for f in self.expand(files) if os.path.exists(os.path.join(ROOT, f))]
        if not files:
            return set(), {}
        seeds, file_tests = set(), {}
        for f, owners in owners_by_file(files).items():
            own = own_file_test(f)
            if own in owners:
                file_tests[own] = {o for o in owners if o != own}
            else:
                seeds |= {o for o in owners if not o.startswith(FILE_TESTS)}
        for f in files:
            seeds |= self.users.get(f, set())
            for dest in self.exported_as.get(f, []):
                seeds |= self.dist_users.get(dest, set())
        return seeds, file_tests

    def select(self, files):
        if self.touches_build_system(files):
            return set(self.all_tests)
        seeds, file_tests = self.seeds(files)
        if not seeds:
            return set(file_tests)
        tests = query(
            "kind(moz_test, rdeps(//:, set("
            + " ".join(f"//:{s}" for s in sorted(seeds))
            + ")))"
        )
        tests = {t for t in tests if not t.startswith(FILE_TESTS)}
        return tests | {t for t, dirs in file_tests.items() if not dirs & tests}

    def graph_only(self, files):
        files = [f for f in files if os.path.exists(os.path.join(ROOT, f))]
        if not files:
            return set()
        tests = query(
            "kind(moz_test, rdeps(//:, " + " + ".join(f"owner('{f}')" for f in files) + "))"
        )
        return {t for t in tests if not t.startswith(FILE_TESTS)}


def suite(t):
    return t.split("_", 1)[0]


def describe(tests, total):
    by = Counter(suite(t) for t in tests)
    parts = ", ".join(f"{n} {s}" for s, n in sorted(by.items()))
    return f"{len(tests)} of {total} test targets" + (f" ({parts})" if parts else "")


def history(sel, n):
    revs = git("log", f"-{n}", "--format=%h", "origin/main", "--", *SM_PATHS).split()
    rows = []
    for rev in revs:
        files = git("diff-tree", "--no-commit-id", "--name-only", "-r", rev).split()
        sm = [f for f in files if f.startswith(tuple(SM_PATHS))]
        tests = sel.select(sm)
        subject = git("log", "-1", "--format=%s", rev).strip()[:70]
        rows.append((rev, len(tests), subject))
    total = len(sel.all_tests)
    for rev, k, subject in rows:
        print(f"{rev}  {k:3d}/{total}  {subject}")
    ks = sorted(k for _, k, _ in rows)
    print()
    print(f"{len(rows)} commits, median {ks[len(ks) // 2]} of {total} test targets")
    for k, n in sorted(Counter(ks).items()):
        print(f"  {k:3d} targets: {n} commits")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--git", help="files changed in REV_OR_RANGE (e.g. HEAD~3..HEAD)")
    ap.add_argument("--history", type=int, help="evaluate the last N SpiderMonkey commits")
    ap.add_argument("--compare", action="store_true", help="also show the graph-only answer")
    ap.add_argument("--run", action="store_true", help="run the selected tests with buck2 test")
    ap.add_argument("--list", action="store_true", help="print the selected targets")
    args = ap.parse_args()
    sel = Selector()
    if args.history:
        return history(sel, args.history)

    files = list(args.files)
    if args.git:
        files += git("diff", "--name-only", args.git).split()
    total = len(sel.all_tests)
    for f in files:
        line = f"{f}: {describe(sel.select([f]), total)}"
        if args.compare:
            line += f"; graph globs alone: {len(sel.graph_only([f]))}"
        print(line)
    selected = sel.select(files)
    print(f"\nall files together: {describe(selected, total)}")
    if args.list:
        for t in sorted(selected):
            print(f"  //:{t}")
    if args.run and selected:
        return subprocess.call([BUCK2, "test", *[f"//:{t}" for t in sorted(selected)]], cwd=ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
