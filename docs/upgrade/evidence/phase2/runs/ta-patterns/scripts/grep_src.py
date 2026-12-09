"""Print lines of installed library sources matching a regex. Usage: grep_src.py SITE_PKGS_SUBDIR REGEX [MAXLINES]"""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
rx = re.compile(sys.argv[2])
limit = int(sys.argv[3]) if len(sys.argv) > 3 else 60
n = 0
for p in sorted(root.rglob("*.py")):
    for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if rx.search(line):
            print(f"{p.relative_to(root)}:{i}: {line.strip()[:160]}")
            n += 1
            if n >= limit:
                sys.exit(0)
