"""Extract the developer-written description of the Ajaib Kripto Google Play listing (coin.ajaib.co.id).

Stores only the description text (developer marketing copy) and the 'updated on' marker for evidence.
Output: evidence/play_ajaib_kripto_description.txt and play_listing_output.json
"""

from __future__ import annotations

import html
import json
import pathlib
import re
from datetime import UTC, datetime

import httpx

URL = "https://play.google.com/store/apps/details?id=coin.ajaib.co.id&hl=id&gl=ID"


def main() -> None:
    r = httpx.get(URL, timeout=30.0, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"},
                  follow_redirects=True)
    text = r.text
    out: dict[str, object] = {"url": URL, "status": r.status_code, "fetched_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    m = re.search(r'data-g-id="description"[^>]*>(.*?)</div>', text, re.S)
    desc = ""
    if m:
        desc = html.unescape(re.sub(r"<br\s*/?>", "\n", m.group(1)))
        desc = re.sub(r"<[^>]+>", "", desc).strip()
    if not desc:
        m2 = re.search(r'<meta name="description" content="([^"]*)"', text)
        desc = html.unescape(m2.group(1)) if m2 else ""
    out["description_chars"] = len(desc)
    kw = re.findall(r"[^\n]*(?:biaya|fee|spread|pajak|minimal|Rp ?\d|order ?book|CFX|OJK|Bappebti|perpetual|futures|USDT|IDR)[^\n]*", desc, re.I)
    out["keyword_lines"] = kw[:30]
    upd = re.search(r"(Diupdate pada|Diperbarui pada|Updated on)</div><div[^>]*>([^<]+)<", text)
    out["updated_on"] = upd.group(2) if upd else None
    ev = pathlib.Path("evidence")
    ev.mkdir(exist_ok=True)
    (ev / "play_ajaib_kripto_description.txt").write_text(desc, encoding="utf-8")
    with open("play_listing_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=True)
    print(json.dumps(out, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
