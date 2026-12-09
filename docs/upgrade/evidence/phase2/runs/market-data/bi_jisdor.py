"""Parse the latest JISDOR rows from the Bank Indonesia JISDOR page (HTML table). Output: bi_jisdor_output.json"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime

import httpx

URL = "https://www.bi.go.id/id/statistik/informasi-kurs/jisdor/default.aspx"


def main() -> None:
    r = httpx.get(URL, timeout=30.0, headers={"User-Agent": "Mozilla/5.0 (ctp-research)"}, follow_redirects=True)
    text = r.text
    # Collect table rows and keep those that contain a date and a rupiah number.
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(cells) >= 2 and re.search(r"20\d\d", cells[0]) and re.search(r"\d", cells[1]):
            rows.append(cells[:3])
    links = sorted(set(re.findall(r'href="([^"]*(?:xls|xlsx|csv|Download|download)[^"]*)"', text)))[:10]
    out = {
        "url": URL,
        "fetched_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": r.status_code,
        "rows_first5": rows[:5],
        "n_rows": len(rows),
        "download_links": links,
    }
    if not rows:
        i = text.find("JISDOR")
        out["snippet_around_first_number_table"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text[text.find("<table") : text.find("<table") + 3000]))[:1500]
    with open("bi_jisdor_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
