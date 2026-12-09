"""Small real smoke tests per library, run with that library's venv python:
  v-gdeltdoc  -> gdeltdoc   (1 request)
  v-pytrends  -> pytrends   (1-2 requests)
  v-atproto   -> atproto    (2 requests to the public AppView, unauthenticated)
  v-asyncpraw -> asyncpraw  (no network: shows credentials are mandatory)
  v-telethon  -> telethon   (no network: shows api_id/api_hash + login are mandatory)
Writes evidence/smoke_<lib>.json"""
import json
import sys
import time
import traceback
from pathlib import Path

EV = Path(__file__).parent / "evidence"


def t_gdeltdoc():
    from gdeltdoc import Filters, GdeltDoc
    import gdeltdoc
    f = Filters(keyword="bitcoin", timespan="1d", num_records=50)
    t0 = time.perf_counter()
    try:
        df = GdeltDoc().article_search(f)
        return {"version": getattr(gdeltdoc, "__version__", "1.12.0"), "ok": True, "rows": len(df), "cols": list(df.columns)[:10],
                "ms": int((time.perf_counter() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}", "ms": int((time.perf_counter() - t0) * 1000)}


def t_pytrends():
    from pytrends.request import TrendReq
    t0 = time.perf_counter()
    try:
        p = TrendReq(hl="en-US", tz=0, timeout=(10, 25))
        p.build_payload(["bitcoin"], timeframe="now 1-d")
        df = p.interest_over_time()
        return {"ok": True, "rows": len(df), "ms": int((time.perf_counter() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}", "ms": int((time.perf_counter() - t0) * 1000)}


def t_atproto():
    import atproto
    from atproto import Client
    from importlib.metadata import version
    out = {"version": version("atproto"), "httpx": version("httpx")}
    c = Client(base_url="https://public.api.bsky.app/xrpc")
    for key, fn in {
        "get_profile_bsky_app": lambda: c.app.bsky.actor.get_profile({"actor": "bsky.app"}).followers_count,
        "search_actors_coindesk": lambda: [(a.handle, a.display_name) for a in c.app.bsky.actor.search_actors({"q": "coindesk", "limit": 5}).actors],
    }.items():
        t0 = time.perf_counter()
        try:
            out[key] = {"ok": True, "value": fn(), "ms": int((time.perf_counter() - t0) * 1000)}
        except Exception as e:  # noqa: BLE001
            out[key] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
    return out


def t_asyncpraw():
    import asyncpraw
    try:
        asyncpraw.Reddit(user_agent="python:ctp-research:v0.1")
        return {"version": asyncpraw.__version__, "ok": True}
    except Exception as e:  # noqa: BLE001
        return {"version": asyncpraw.__version__, "ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}


def t_telethon():
    import telethon
    from telethon import TelegramClient
    try:
        TelegramClient("x", None, None)
        return {"version": telethon.__version__, "ok": True}
    except Exception as e:  # noqa: BLE001
        return {"version": telethon.__version__, "ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}",
                "note": "needs api_id/api_hash from my.telegram.org + phone login; not attempted"}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    lib = sys.argv[1]
    try:
        res = globals()[f"t_{lib}"]()
    except Exception:  # noqa: BLE001
        res = {"crash": traceback.format_exc()[-800:]}
    (EV / f"smoke_{lib}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(lib, json.dumps(res, ensure_ascii=False, default=str)[:1500])


if __name__ == "__main__":
    main()
