"""Collect GitHub and PyPI facts for the Phase 2 candidates (stdlib only, unauthenticated).

Usage (from the repo root):  python docs/upgrade/evidence/github_metrics.py

Writes github_metrics.json and github_metrics.md next to this file. Unauthenticated
GitHub limits: 60 core requests/hour and 10 search requests/minute per IP, so this
script makes one core call per repo and paces the open-PR searches.
Stars and forks are popularity indicators only, not evidence of quality.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "crypto-trading-platform-research/1.0"

# (area, github repo or None, pypi package or None)
CANDIDATES: list[tuple[str, str | None, str | None]] = [
    ("market-data", "ccxt/ccxt", "ccxt"),
    ("market-data", "ranaroussi/yfinance", "yfinance"),
    ("market-data", "fawazahmed0/exchange-api", None),
    ("market-data", "lineofflight/frankfurter", None),
    ("ta-patterns", "TA-Lib/ta-lib-python", "TA-Lib"),
    ("ta-patterns", "TA-Lib/ta-lib", None),
    ("ta-patterns", "twopirllc/pandas-ta", "pandas-ta"),
    ("ta-patterns", "bukosabino/ta", "ta"),
    ("ta-patterns", "nardew/talipp", "talipp"),
    ("ta-patterns", "facioquo/stock-indicators-python", "stock-indicators"),
    ("ta-patterns", "cirla/tulipy", "tulipy"),
    ("ta-patterns", "peerchemist/finta", "finta"),
    ("backtest", "mementum/backtrader", "backtrader"),
    ("backtest", "kernc/backtesting.py", "backtesting"),
    ("backtest", "polakowo/vectorbt", "vectorbt"),
    ("backtest", "freqtrade/freqtrade", "freqtrade"),
    ("backtest", "nautechsystems/nautilus_trader", "nautilus_trader"),
    ("backtest", "ranaroussi/quantstats", "quantstats"),
    ("news-community", "kurtmckee/feedparser", "feedparser"),
    ("news-community", "adbar/trafilatura", "trafilatura"),
    ("news-community", "AndyTheFactory/newspaper4k", "newspaper4k"),
    ("news-community", "alex9smith/gdelt-doc-api", "gdeltdoc"),
    ("news-community", "mortada/fredapi", "fredapi"),
    ("news-community", "MarshalX/atproto", "atproto"),
    ("news-community", "bluesky-social/jetstream", None),
    ("news-community", "praw-dev/praw", "praw"),
    ("news-community", "praw-dev/asyncpraw", "asyncpraw"),
    ("news-community", "cjhutto/vaderSentiment", "vaderSentiment"),
    ("news-community", "ProsusAI/finBERT", None),
    ("news-community", "LonamiWebs/Telethon", "telethon"),
    ("agents-telegram", "langchain-ai/langgraph", "langgraph"),
    ("agents-telegram", "googleapis/python-genai", "google-genai"),
    ("agents-telegram", "pydantic/pydantic-ai", "pydantic-ai"),
    ("agents-telegram", "python-telegram-bot/python-telegram-bot", "python-telegram-bot"),
    ("agents-telegram", "aiogram/aiogram", "aiogram"),
    ("agents-telegram", "matplotlib/mplfinance", "mplfinance"),
    ("agents-telegram", "modelcontextprotocol/python-sdk", "mcp"),
    ("agents-telegram", "modelcontextprotocol/servers", None),
    ("agents-telegram", "anthropics/skills", None),
    ("agents-telegram", "agentskills/agentskills", None),
]


def get_json(url: str) -> tuple[int, object, dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read()), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload: object = json.loads(body)
        except ValueError:
            payload = body[:200]
        return exc.code, payload, dict(exc.headers)
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}", {}


def github(repo: str) -> dict[str, object]:
    status, data, headers = get_json(f"https://api.github.com/repos/{repo}")
    out: dict[str, object] = {"status": status, "rate_remaining": headers.get("X-RateLimit-Remaining")}
    if status == 200 and isinstance(data, dict):
        lic = data.get("license") or {}
        out.update(
            full_name=data.get("full_name"),
            stars=data.get("stargazers_count"),
            forks=data.get("forks_count"),
            open_issues_and_prs=data.get("open_issues_count"),
            pushed_at=data.get("pushed_at"),
            archived=data.get("archived"),
            license=lic.get("spdx_id") if isinstance(lic, dict) else None,
            description=(data.get("description") or "")[:120],
        )
        query = urllib.parse.quote(f"repo:{data.get('full_name')} type:pr state:open")
        s_status, s_data, _ = get_json(f"https://api.github.com/search/issues?q={query}&per_page=1")
        if s_status == 200 and isinstance(s_data, dict):
            out["open_prs"] = s_data.get("total_count")
        else:
            out["open_prs_error"] = s_status
        time.sleep(6.5)  # search API: 10 requests/minute unauthenticated
    else:
        out["error"] = data if isinstance(data, str) else (data or {}).get("message")  # type: ignore[union-attr]
    return out


def pypi(package: str) -> dict[str, object]:
    status, data, _ = get_json(f"https://pypi.org/pypi/{package}/json")
    if status != 200 or not isinstance(data, dict):
        return {"status": status}
    info = data.get("info", {})
    files = data.get("urls", [])
    names = [f.get("filename", "") for f in files]
    uploaded = min((f.get("upload_time_iso_8601", "") for f in files), default="")
    cp312_linux = any("cp312" in n and "manylinux" in n and "x86_64" in n for n in names)
    abi3_linux = any("abi3" in n and "manylinux" in n and "x86_64" in n for n in names)
    pure = any(n.endswith("py3-none-any.whl") or n.endswith("py2.py3-none-any.whl") for n in names)
    return {
        "status": status,
        "version": info.get("version"),
        "released": uploaded[:10],
        "requires_python": info.get("requires_python"),
        "license": info.get("license_expression") or (info.get("license") or "")[:40],
        "wheel": "pure" if pure else ("cp312-linux" if cp312_linux else ("abi3-linux" if abi3_linux else "sdist-only?")),
    }


def main() -> None:
    now = datetime.now(UTC)
    results = []
    for area, repo, package in CANDIDATES:
        row: dict[str, object] = {"area": area, "repo": repo, "pypi": package}
        if repo:
            row["github"] = github(repo)
        if package:
            row["pypi_info"] = pypi(package)
        results.append(row)
        print(f"{area:16} {repo or '-':45} {package or '-'}", flush=True)
    doc = {"retrieved_utc": now.isoformat(timespec="seconds"), "results": results}
    (HERE / "github_metrics.json").write_text(json.dumps(doc, indent=2), encoding="utf-8", newline="\n")

    wib = (now + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M WIB")
    lines = [
        "# GitHub & PyPI metrics (Phase 2)",
        "",
        f"Diambil: {wib} oleh `github_metrics.py` (GitHub API tanpa autentikasi, PyPI JSON API).",
        "Stars/forks hanya indikator popularitas, bukan bukti kualitas. `issues+PR` = open_issues_count GitHub.",
        "",
        "| Area | Repo | Stars | Forks | Issues+PR | PR terbuka | Push terakhir | Arsip | Lisensi | PyPI | Rilis | requires_python | Wheel |",
        "|---|---|---:|---:|---:|---:|---|---|---|---|---|---|---|",
    ]
    for row in results:
        gh = row.get("github") or {}
        pp = row.get("pypi_info") or {}
        if gh and gh.get("status") != 200:
            gh_cells = [f"HTTP {gh.get('status')}", "", "", "", "", "", ""]
        else:
            gh_cells = [
                str(gh.get("stars", "")),
                str(gh.get("forks", "")),
                str(gh.get("open_issues_and_prs", "")),
                str(gh.get("open_prs", gh.get("open_prs_error", ""))),
                str(gh.get("pushed_at", ""))[:10],
                "YA" if gh.get("archived") else ("tidak" if gh else ""),
                str(gh.get("license", "")),
            ]
        pp_cells = (
            [f"{row['pypi']} {pp.get('version', '')}", str(pp.get("released", "")),
             str(pp.get("requires_python", "")), str(pp.get("wheel", ""))]
            if row["pypi"]
            else ["-", "", "", ""]
        )
        lines.append("| " + " | ".join([str(row["area"]), str(row["repo"] or "-"), *gh_cells, *pp_cells]) + " |")
    (HERE / "github_metrics.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("written github_metrics.json and github_metrics.md")


if __name__ == "__main__":
    main()
