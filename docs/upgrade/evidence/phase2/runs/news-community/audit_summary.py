"""Summarise pip-audit reports: vulnerable packages excluding the venv-bundled pip."""
import re
from pathlib import Path

EV = Path(__file__).parent / "evidence"
lines_out = []
for f in sorted(EV.glob("pip_audit_v-*.txt")):
    txt = f.read_text(encoding="utf-8", errors="replace")
    found = re.search(r"(Found \d+ known vulnerabilit\w+ in \d+ packages?|No known vulnerabilities found)", txt)
    rows = re.findall(r"^([A-Za-z0-9_.\-]+)\s+(\d[\w.\-+]*)\s+((?:PYSEC|GHSA|CVE)-[\w\-]+)\s+(\S*)", txt, re.M)
    nonpip = sorted({(n, v, i, fx) for n, v, i, fx in rows if n.lower() != "pip"})
    lines_out.append(f"{f.stem}: {found.group(1) if found else 'n/a'} | non-pip: {nonpip if nonpip else 'none'}")
(EV / "pip_audit_summary.txt").write_text("\n".join(lines_out) + "\n", encoding="utf-8")
print("\n".join(lines_out))
