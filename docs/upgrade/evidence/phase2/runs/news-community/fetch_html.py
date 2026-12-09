"""Fetch 3 article pages once (robots.txt checked) and cache them for offline extraction tests.
Article links are taken from today's feed smoke test (Protos, CNBC Indonesia market, Antara)."""
import json
import sys
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlsplit

import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
BASE = Path(__file__).parent
CACHE = BASE / "evidence" / "html_cache"
CACHE.mkdir(parents=True, exist_ok=True)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    fr = json.loads((BASE / "evidence" / "feeds_result.json").read_text(encoding="utf-8"))["results"]
    pick = {r["name"]: r["sample"]["link"] for r in fr if r.get("ok") and r["name"] in ("Protos", "CNBC Indonesia market", "Antara ekonomi-finansial")}
    meta = {}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as c:
        for name, url in pick.items():
            p = urlsplit(url)
            rp = urllib.robotparser.RobotFileParser()
            rr = c.get(f"{p.scheme}://{p.netloc}/robots.txt")
            rp.parse(rr.text.splitlines() if rr.status_code == 200 else [])
            allowed = rp.can_fetch("*", url)
            entry = {"url": url, "robots_allowed": allowed}
            if allowed:
                t0 = time.perf_counter()
                r = c.get(url)
                entry.update(status=r.status_code, latency_ms=int((time.perf_counter() - t0) * 1000), bytes=len(r.content))
                fn = name.replace(" ", "_").replace("-", "_") + ".html"
                (CACHE / fn).write_bytes(r.content)
                entry["file"] = fn
            meta[name] = entry
            print(name, entry)
    (CACHE / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
