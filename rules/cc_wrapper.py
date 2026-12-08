"""Run a compiler with -MD and rewrite its dep file into Buck2's format.

Usage: cc_wrapper.py <buck-dep-file> -- <compiler command...>
"""

import os
import subprocess
import sys


def main():
    dep_out = sys.argv[1]
    assert sys.argv[2] == "--"
    cmd = sys.argv[3:]
    make_dep = dep_out + ".mk"
    rc = subprocess.call(cmd + ["-MD", "-MF", make_dep])
    if rc:
        return rc
    with open(make_dep) as fh:
        text = fh.read().replace("\\\n", " ")
    os.unlink(make_dep)
    root = os.getcwd() + "/"
    seen = set()
    with open(dep_out, "w") as fh:
        for p in text.split(":", 1)[1].split():
            if os.path.isabs(p):
                if not p.startswith(root):
                    continue
                p = p[len(root) :]
            p = os.path.normpath(p)
            if p not in seen:
                seen.add(p)
                fh.write(p + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
