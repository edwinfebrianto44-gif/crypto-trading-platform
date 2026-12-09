"""Fetch the PMK 50/2025 text from official/public-domain sources and extract the tax-rate articles.

Tries JDIH Kemenkeu first, then Wikimedia Commons (public-domain copy). Output: pmk50_fetch_output.json,
evidence/pmk50_2025.pdf (if downloaded) and evidence/pmk50_2025_extract.txt (selected passages).
"""

from __future__ import annotations

import io
import json
import pathlib
import re
from datetime import UTC, datetime

import httpx

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 (ctp-research personal)"}
CANDIDATES = [
    "https://commons.wikimedia.org/w/api.php?action=query&titles=File:Peraturan_Menteri_Keuangan_Nomor_50_Tahun_2025.pdf&prop=imageinfo&iiprop=url&format=json",
    # Official JDIH Kemenkeu download link found in https://jdih.kemenkeu.go.id/dok/pmk-50-tahun-2025
    "https://jdih.kemenkeu.go.id/api/download/66a7633b-9e1b-4a54-9046-5320aa96c7e1/2025pmkeuangan050.pdf",
]


def main() -> None:
    ev = pathlib.Path("evidence")
    ev.mkdir(exist_ok=True)
    out: dict[str, object] = {"fetched_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    pdf_bytes = None
    with httpx.Client(timeout=60.0, headers=UA, follow_redirects=True) as http:
        r = http.get(CANDIDATES[0])
        out["commons_api"] = {"status": r.status_code, "ctype": r.headers.get("content-type"), "head": r.text[:200]}
        url = None
        if r.status_code == 200 and "json" in (r.headers.get("content-type") or ""):
            pages = r.json()["query"]["pages"]
            for p in pages.values():
                url = (p.get("imageinfo") or [{}])[0].get("url")
        if url:
            r2 = http.get(url)
            out["commons_pdf"] = {"url": url, "status": r2.status_code, "bytes": len(r2.content)}
            if r2.status_code == 200 and r2.content[:4] == b"%PDF":
                pdf_bytes = r2.content
        if pdf_bytes is None:
            r3 = http.get(CANDIDATES[1])
            out["jdih_try"] = {"status": r3.status_code, "ctype": r3.headers.get("content-type"), "bytes": len(r3.content)}
            if r3.status_code == 200 and r3.content[:4] == b"%PDF":
                pdf_bytes = r3.content
    if pdf_bytes:
        (ev / "pmk50_2025.pdf").write_bytes(pdf_bytes)
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        out["pages"] = len(reader.pages)
        flat = re.sub(r"\s+", " ", text)
        keys = [r"0,21%", r"1%\s*\(satu persen\)", r"0,1%", r"tidak dipungut", r"tidak dikenai Pajak Pertambahan Nilai",
                r"jasa penyediaan sarana elektronik", r"Penambang", r"mulai berlaku", r"besaran tertentu", r"PPMSE dalam negeri",
                r"luar negeri"]
        passages = []
        for k in keys:
            for m in list(re.finditer(k, flat))[:3]:
                passages.append(f"[{k}] ..." + flat[max(0, m.start() - 260) : m.end() + 200] + "...")
        (ev / "pmk50_2025_extract.txt").write_text("\n\n".join(passages), encoding="utf-8")
        out["n_passages"] = len(passages)
    with open("pmk50_fetch_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=True)
    print(json.dumps(out, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
