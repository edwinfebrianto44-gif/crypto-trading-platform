"""Offline extraction smoke test on cached HTML (no network). Run once with each venv:
  v-trafilatura\\Scripts\\python.exe extract_test.py trafilatura
  v-newspaper4k\\Scripts\\python.exe extract_test.py newspaper4k
Writes evidence/extract_<lib>.json (lengths, metadata, timings, first 200 chars only)."""
import json
import sys
import time
import tracemalloc
from pathlib import Path

BASE = Path(__file__).parent
CACHE = BASE / "evidence" / "html_cache"


def run_trafilatura(html: str, url: str) -> dict:
    import trafilatura
    t0 = time.perf_counter()
    text = trafilatura.extract(html, url=url, include_comments=False, favor_precision=True) or ""
    md = trafilatura.extract_metadata(html, default_url=url)
    dt = time.perf_counter() - t0
    return {"version": trafilatura.__version__, "ms": int(dt * 1000), "text_len": len(text), "text_head": text[:200],
            "title": md.title if md else None, "date": md.date if md else None, "author": md.author if md else None,
            "sitename": md.sitename if md else None}


def run_newspaper(html: str, url: str) -> dict:
    import newspaper
    t0 = time.perf_counter()
    a = newspaper.Article(url)
    a.download(input_html=html)
    a.parse()
    dt = time.perf_counter() - t0
    return {"version": newspaper.__version__, "ms": int(dt * 1000), "text_len": len(a.text or ""), "text_head": (a.text or "")[:200],
            "title": a.title, "date": a.publish_date.isoformat() if a.publish_date else None, "authors": a.authors[:3]}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    lib = sys.argv[1]
    meta = json.loads((CACHE / "meta.json").read_text(encoding="utf-8"))
    out = {}
    tracemalloc.start()
    t_import = time.perf_counter()
    if lib == "trafilatura":
        import trafilatura  # noqa: F401
    else:
        import newspaper  # noqa: F401
    out["_import_ms"] = int((time.perf_counter() - t_import) * 1000)
    for name, m in meta.items():
        if "file" not in m:
            continue
        html = (CACHE / m["file"]).read_text(encoding="utf-8", errors="replace")
        try:
            out[name] = run_trafilatura(html, m["url"]) if lib == "trafilatura" else run_newspaper(html, m["url"])
        except Exception as e:  # noqa: BLE001
            out[name] = {"error": f"{type(e).__name__}: {e}"[:300]}
        print(name, json.dumps(out[name], ensure_ascii=False)[:500])
    cur, peak = tracemalloc.get_traced_memory()
    out["_peak_python_alloc_mb"] = round(peak / 1e6, 1)
    (BASE / "evidence" / f"extract_{lib}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
