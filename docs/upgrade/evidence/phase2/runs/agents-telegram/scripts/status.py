"""Print the last lines of every install log (progress check)."""

from pathlib import Path

ev = Path(__file__).resolve().parent.parent / "evidence"
for log in sorted(ev.glob("install_*.log")):
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = [ln for ln in lines if ln.strip()][-2:]
    print(f"{log.name}: {' | '.join(t[:220] for t in tail)}")
