"""Print selected articles (Pasal 2-5, 11-12, 17-18) of PMK 50/2025 from evidence/pmk50_2025.pdf for review."""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

reader = PdfReader(Path("evidence/pmk50_2025.pdf"))
flat = re.sub(r"\s+", " ", "\n".join((p.extract_text() or "") for p in reader.pages))
for label in ("Pasal 3 ", "Pasal 4 ", "Pasal 5 ", "Pasal 11 ", "Pasal 17 "):
    i = flat.find(label)
    print(f"===== {label.strip()} @ {i}")
    print(flat[i : i + 1100] if i >= 0 else "not found")
Path("evidence/pmk50_2025_fulltext.txt").write_text(flat, encoding="utf-8")
