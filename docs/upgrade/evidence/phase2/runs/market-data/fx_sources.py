"""Fetch every candidate USD/IDR and USDT/IDR source once and record value + source timestamp.

Output: fx_sources_output.json (one entry per source: url, http status or error, value, source time).
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx

UA = {"User-Agent": "Mozilla/5.0 (ctp-research; personal non-commercial test)"}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def get(http: httpx.Client, url: str, **kw: Any) -> tuple[httpx.Response | None, str | None, float]:
    t0 = time.perf_counter()
    try:
        r = http.get(url, **kw)
        return r, None, round(time.perf_counter() - t0, 2)
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {str(exc)[:200]}", round(time.perf_counter() - t0, 2)


def record(out: dict, name: str, url: str, r: httpx.Response | None, err: str | None, secs: float, extract) -> None:  # type: ignore[no-untyped-def]
    entry: dict[str, Any] = {"url": url, "fetched_utc": now(), "seconds": secs}
    if err:
        entry["error"] = err
    else:
        assert r is not None
        entry["status"] = r.status_code
        entry["content_type"] = r.headers.get("content-type")
        if r.status_code == 200:
            try:
                entry.update(extract(r))
            except Exception as exc:  # noqa: BLE001
                entry["parse_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                entry["body_head"] = r.text[:300]
        else:
            entry["body_head"] = r.text[:300]
    out[name] = entry


def main() -> None:
    out: dict[str, Any] = {"started_utc": now()}
    with httpx.Client(timeout=20.0, headers=UA, follow_redirects=True) as http:
        # (a) Indodax USDT/IDR ticker (legacy public API and TAPI v2 public)
        for name, url in [
            ("indodax_legacy_ticker_usdtidr", "https://indodax.com/api/ticker/usdtidr"),
            ("indodax_tapi2_bookTicker_usdtidr", "https://api.indodax.com/api/v2/ticker/bookTicker?symbol=USDTIDR"),
        ]:
            r, e, s = get(http, url)
            record(out, name, url, r, e, s, lambda r: {"body": r.json()})
        # Binance USDT/IDR (spot pair, data-api host)
        url = "https://data-api.binance.vision/api/v3/ticker/bookTicker?symbol=USDTIDR"
        r, e, s = get(http, url)
        record(out, "binance_bookTicker_usdtidr", url, r, e, s,
               lambda r: {"bid": float(r.json()["bidPrice"]), "ask": float(r.json()["askPrice"]),
                          "value": round((float(r.json()["bidPrice"]) + float(r.json()["askPrice"])) / 2, 2),
                          "source_time": r.headers.get("date"), "kind": "USDT/IDR crypto market, mid"})
        # (b) Frankfurter (ECB reference rates)
        for name, url in [
            ("frankfurter_dev_v1", "https://api.frankfurter.dev/v1/latest?base=USD&symbols=IDR"),
            ("frankfurter_app", "https://api.frankfurter.app/latest?from=USD&to=IDR"),
        ]:
            r, e, s = get(http, url)
            record(out, name, url, r, e, s,
                   lambda r: {"value": r.json()["rates"]["IDR"], "source_time": r.json().get("date"), "body": r.json(),
                              "kind": "USD/IDR derived from ECB EUR reference rates (daily ~16:00 CET)"})
        url = "https://api.frankfurter.dev/v1/currencies"
        r, e, s = get(http, url)
        record(out, "frankfurter_currencies_has_IDR", url, r, e, s, lambda r: {"IDR": r.json().get("IDR"), "n": len(r.json())})
        # (c) fawazahmed0/exchange-api via jsDelivr and Cloudflare Pages
        for name, url in [
            ("fawaz_jsdelivr_usd", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json"),
            ("fawaz_pages_usd", "https://latest.currency-api.pages.dev/v1/currencies/usd.json"),
            ("fawaz_jsdelivr_usdt", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usdt.json"),
        ]:
            r, e, s = get(http, url)
            cur = url.rsplit("/", 1)[-1].removesuffix(".json")
            record(out, name, url, r, e, s,
                   lambda r, cur=cur: {"value": r.json()[cur]["idr"], "source_time": r.json().get("date"),
                                       "n_currencies": len(r.json()[cur])})
        # (d) ExchangeRate-API open access
        url = "https://open.er-api.com/v6/latest/USD"
        r, e, s = get(http, url)
        record(out, "open_er_api", url, r, e, s,
               lambda r: {"value": r.json()["rates"]["IDR"], "source_time": r.json().get("time_last_update_utc"),
                          "next_update": r.json().get("time_next_update_utc"), "provider": r.json().get("provider"),
                          "terms": r.json().get("terms_of_use"), "result": r.json().get("result")})
        # (e) Bank Indonesia JISDOR page
        url = "https://www.bi.go.id/id/statistik/informasi-kurs/jisdor/default.aspx"
        r, e, s = get(http, url)

        def bi_extract(r: httpx.Response) -> dict[str, Any]:
            text = r.text
            # rows look like: <td>9 Desember 2026</td> ... <td>18.xxx,00</td>
            vals = re.findall(r"(\d{1,2} [A-Z][a-z]+ 20\d\d)\s*</td>\s*<td[^>]*>\s*([\d.]+,\d\d)", text)
            return {"len": len(text), "rows_found": vals[:5], "title": (re.search(r"<title>(.*?)</title>", text, re.S) or [None, None])[1]}

        record(out, "bank_indonesia_jisdor_html", url, r, e, s, bi_extract)
        # (f) Other Indonesian crypto venues (public endpoints, unofficial where noted)
        url = "https://www.tokocrypto.com/open/v1/common/symbols"
        r, e, s = get(http, url)

        def toko_extract(r: httpx.Response) -> dict[str, Any]:
            data = r.json()
            lst = data.get("data", {}).get("list", [])
            pick = [x for x in lst if x.get("symbol") in ("USDT_IDR", "BTC_IDR", "ETH_IDR", "BTC_USDT")]
            return {"n_symbols": len(lst), "picked": [{k: x.get(k) for k in ("symbol", "type", "baseAsset", "quoteAsset", "spotTradingEnable")} for x in pick],
                    "type_counts": {t: sum(1 for x in lst if str(x.get("type")) == t) for t in {str(x.get("type")) for x in lst}}}

        record(out, "tokocrypto_symbols", url, r, e, s, toko_extract)
        url = "https://api.pintu.co.id/v2/trade/price-changes"
        r, e, s = get(http, url)

        def pintu_extract(r: httpx.Response) -> dict[str, Any]:
            data = r.json()
            payload = data.get("payload", data)
            rows = [x for x in payload if isinstance(x, dict) and str(x.get("pair", "")).lower() in ("usdt/idr", "btc/idr")]
            return {"n": len(payload) if isinstance(payload, list) else None, "rows": rows[:3]}

        record(out, "pintu_price_changes_unofficial", url, r, e, s, pintu_extract)
        url = "https://api.reku.id/v2/price"
        r, e, s = get(http, url)
        record(out, "reku_price_guess", url, r, e, s, lambda r: {"body_head": r.text[:300]})
        # Extra: floatrates daily feed
        url = "https://www.floatrates.com/daily/usd.json"
        r, e, s = get(http, url)
        record(out, "floatrates_daily", url, r, e, s,
               lambda r: {"value": r.json()["idr"]["rate"], "source_time": r.json()["idr"]["date"]})
        # Extra: Yahoo chart endpoint (used by yfinance)
        url = "https://query1.finance.yahoo.com/v8/finance/chart/IDR=X?interval=1m&range=1d"
        r, e, s = get(http, url)

        def yahoo_extract(r: httpx.Response) -> dict[str, Any]:
            meta = r.json()["chart"]["result"][0]["meta"]
            return {"value": meta.get("regularMarketPrice"),
                    "source_time": datetime.fromtimestamp(meta.get("regularMarketTime", 0), UTC).isoformat(timespec="seconds"),
                    "exchangeName": meta.get("exchangeName"), "dataGranularity": meta.get("dataGranularity")}

        record(out, "yahoo_chart_IDR=X", url, r, e, s, yahoo_extract)
    with open("fx_sources_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
