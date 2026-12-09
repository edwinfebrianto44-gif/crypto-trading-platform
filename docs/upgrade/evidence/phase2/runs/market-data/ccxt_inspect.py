"""Offline inspection of ccxt: Indonesian exchanges, Indodax/Tokocrypto capabilities, ccxt.pro bundling.

No network calls. Output: ccxt_inspect_output.json
"""

from __future__ import annotations

import importlib.metadata as md
import json
import time

t0 = time.perf_counter()
import ccxt  # noqa: E402

import_s = time.perf_counter() - t0
t0 = time.perf_counter()
import ccxt.async_support as ccxt_async  # noqa: E402

import_async_s = time.perf_counter() - t0
t0 = time.perf_counter()
import ccxt.pro as ccxt_pro  # noqa: E402

import_pro_s = time.perf_counter() - t0

PUBLIC_METHODS = [
    "fetchMarkets", "fetchCurrencies", "fetchTicker", "fetchTickers", "fetchOrderBook", "fetchTrades",
    "fetchOHLCV", "fetchTime", "fetchStatus", "fetchTradingFees", "fetchBidsAsks",
]
WS_METHODS = ["watchTicker", "watchTickers", "watchOrderBook", "watchTrades", "watchOHLCV", "watchBidsAsks"]


def caps(ex: object, names: list[str]) -> dict[str, object]:
    has = getattr(ex, "has", {})
    return {n: has.get(n) for n in names}


def main() -> None:
    out: dict[str, object] = {
        "ccxt_version": ccxt.__version__,
        "dist_requires": md.requires("ccxt"),
        "import_seconds": {"ccxt": round(import_s, 2), "async_support": round(import_async_s, 2), "pro": round(import_pro_s, 2)},
        "n_exchanges": len(ccxt.exchanges),
        "n_pro_exchanges": len(ccxt_pro.exchanges),
    }
    indonesian = []
    for ex_id in ccxt.exchanges:
        try:
            ex = getattr(ccxt, ex_id)()
        except Exception as exc:  # noqa: BLE001
            out.setdefault("instantiate_errors", {})[ex_id] = repr(exc)[:120]
            continue
        countries = ex.countries or []
        if "ID" in countries:
            indonesian.append(
                {
                    "id": ex_id,
                    "name": ex.name,
                    "countries": countries,
                    "in_pro": ex_id in ccxt_pro.exchanges,
                    "certified": getattr(ex, "certified", None),
                    "pro_flag": getattr(ex, "pro", None),
                    "urls_api": ex.urls.get("api"),
                    "www": ex.urls.get("www"),
                    "rateLimit_ms": ex.rateLimit,
                    "rest_caps": caps(ex, PUBLIC_METHODS),
                    "timeframes": list((ex.timeframes or {}).keys()),
                }
            )
    out["indonesian_exchanges"] = indonesian
    # Indodax public API endpoint map as defined in ccxt
    indodax = ccxt.indodax()
    out["indodax_api_public"] = indodax.api.get("public")
    out["indodax_options"] = {k: v for k, v in indodax.options.items() if not callable(v)}
    out["indodax_timeframes"] = indodax.timeframes
    # Binance capabilities and pro support
    binance = ccxt.binance()
    out["binance_rest_caps"] = caps(binance, PUBLIC_METHODS)
    out["binance_ws_caps"] = caps(ccxt_pro.binance(), WS_METHODS)
    out["binance_urls_api_public"] = binance.urls["api"].get("public")
    out["binance_rateLimit_ms"] = binance.rateLimit
    out["binance_enableRateLimit_default"] = binance.enableRateLimit
    out["binance_fetchMarkets_option"] = binance.options.get("fetchMarkets")
    out["binance_fetchCurrencies_option"] = binance.options.get("fetchCurrencies")
    # Which of the project's exchanges exist in ccxt.pro
    out["pro_has"] = {x: (x in ccxt_pro.exchanges) for x in ("binance", "okx", "indodax", "tokocrypto", "coinbase", "kraken")}
    if "indodax" in ccxt_pro.exchanges:
        out["indodax_ws_caps"] = caps(ccxt_pro.indodax(), WS_METHODS)
    with open("ccxt_inspect_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str)[:12000])


if __name__ == "__main__":
    main()
