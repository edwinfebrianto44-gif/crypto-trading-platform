"""Ajaib Coin Exchange API: download the third-party (apis.io) OpenAPI/auth descriptions, then send ONE
unauthenticated GET to the two endpoints documented as public (server time, exchange info).
No keys, no login, no bypass attempts. Output: ajaib_api_probe_output.json + evidence/ajaib_*.yml
"""

from __future__ import annotations

import json
import pathlib
from datetime import UTC, datetime

import httpx

ART = {
    "openapi_market_info": "https://artifacts.apis.io/ajaib/openapi/ajaib-market-info-api-openapi.yml",
    "authentication": "https://artifacts.apis.io/ajaib/authentication/ajaib-authentication.yml",
    "apis_index": "https://artifacts.apis.io/ajaib/apis.yml",
}
PUBLIC = [
    "https://api.ajaib.co.id/coin/internal/v1/public/time",
    "https://api.ajaib.co.id/coin/internal/v1/public/exchange-info",
]


def main() -> None:
    ev = pathlib.Path("evidence")
    ev.mkdir(exist_ok=True)
    out: dict[str, object] = {"fetched_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    with httpx.Client(timeout=30.0, headers={"User-Agent": "Mozilla/5.0 (ctp-research)"}, follow_redirects=True) as http:
        for name, url in ART.items():
            try:
                r = http.get(url)
                (ev / f"ajaib_{name}.yml").write_text(r.text, encoding="utf-8")
                out[name] = {"status": r.status_code, "bytes": len(r.content)}
            except Exception as exc:  # noqa: BLE001
                out[name] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        for url in PUBLIC:
            try:
                r = http.get(url)
                body = r.text
                out[url] = {"status": r.status_code, "content_type": r.headers.get("content-type"), "bytes": len(r.content),
                            "server": r.headers.get("server"), "body_head": body[:600]}
            except Exception as exc:  # noqa: BLE001
                out[url] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    with open("ajaib_api_probe_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=True)
    print(json.dumps(out, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
