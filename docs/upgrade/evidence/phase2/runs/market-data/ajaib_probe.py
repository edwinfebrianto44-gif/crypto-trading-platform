"""Probe public Ajaib pages (no login) for crypto fee / spread / minimum order information.

Ajaib pages are rendered client-side, so this looks into the raw HTML / Next.js data and the sitemap.
Output: ajaib_probe_output.json (only short snippets around keywords are stored).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import httpx

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": "id-ID,id;q=0.9,en;q=0.5"}
URLS = [
    "https://ajaib.co.id/kripto",
    "https://ajaib.co.id/sitemap.xml",
    "https://ajaib.co.id/robots.txt",
    "https://play.google.com/store/apps/details?id=coin.ajaib.co.id&hl=id&gl=ID",
]
KEYWORDS = r"(biaya|fee|spread|pajak|PPh|PPN|minimal|minimum|order book|orderbook|CFX|bursa|0,1%|0\.1%|0,15%|0,2%|0,21%|0,3%)"


def snippets(text: str, limit: int = 25) -> list[str]:
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    found = []
    for m in re.finditer(KEYWORDS, plain, re.I):
        s = plain[max(0, m.start() - 90) : m.end() + 90].strip()
        if s not in found:
            found.append(s)
        if len(found) >= limit:
            break
    return found


def main() -> None:
    out: dict[str, object] = {"fetched_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    with httpx.Client(timeout=30.0, headers=UA, follow_redirects=True) as http:
        for url in URLS:
            try:
                r = http.get(url)
            except Exception as exc:  # noqa: BLE001
                out[url] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                continue
            entry: dict[str, object] = {"status": r.status_code, "final_url": str(r.url), "bytes": len(r.content)}
            text = r.text
            if url.endswith("sitemap.xml"):
                locs = re.findall(r"<loc>(.*?)</loc>", text)
                entry["n_locs"] = len(locs)
                entry["kripto_or_biaya_locs"] = [u for u in locs if re.search(r"kripto|crypto|biaya|fee|pajak", u, re.I)][:60]
                entry["child_sitemaps"] = [u for u in locs if u.endswith(".xml")][:20]
            elif url.endswith("robots.txt"):
                entry["body"] = text[:800]
            else:
                entry["snippets"] = snippets(text)
                nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
                entry["has_next_data"] = bool(nd)
                if nd:
                    entry["next_data_snippets"] = snippets(nd.group(1), 15)
            out[url] = entry
    with open("ajaib_probe_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    print(json.dumps(out, indent=2, ensure_ascii=False)[:9000])


if __name__ == "__main__":
    main()
