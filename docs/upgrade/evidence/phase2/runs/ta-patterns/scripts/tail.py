"""Print the last N lines of a (utf-8 or utf-16) log file. Usage: python tail.py FILE [N]"""
import sys
from pathlib import Path

p = Path(sys.argv[1])
n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
raw = p.read_bytes()
text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
lines = text.splitlines()
print(f"[{p.name}: {len(raw)} bytes, {len(lines)} lines]")
print("\n".join(lines[-n:]))
