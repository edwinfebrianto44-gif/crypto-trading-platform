"""One-shot reachability + metadata check for HF models, wheel sizes and misc endpoints (a single GET/HEAD each)."""
import json
import sys
import time
from pathlib import Path

import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
OUT = Path(__file__).parent / "evidence"

URLS = [
    ("hf finbert", "https://huggingface.co/api/models/ProsusAI/finbert"),
    ("hf cryptobert", "https://huggingface.co/api/models/ElKulako/cryptobert"),
    ("hf indo search", "https://huggingface.co/api/models?search=indonesian%20sentiment&sort=downloads&direction=-1&limit=8"),
    ("hf indo search2", "https://huggingface.co/api/models?search=indonesia%20sentiment&sort=downloads&direction=-1&limit=8"),
    ("pypi torch", "https://pypi.org/pypi/torch/json"),
    ("pypi onnxruntime", "https://pypi.org/pypi/onnxruntime/json"),
    ("pypi transformers", "https://pypi.org/pypi/transformers/json"),
    ("pypi tokenizers", "https://pypi.org/pypi/tokenizers/json"),
    ("pytorch cpu index", "https://download.pytorch.org/whl/cpu/torch/"),
]


def summarize(name, r):
    if r.status_code != 200:
        return {"status": r.status_code, "head": r.text[:200]}
    if name.startswith("hf finbert") or name.startswith("hf cryptobert"):
        j = r.json()
        return {"status": 200, "id": j.get("id"), "lastModified": j.get("lastModified"), "downloads": j.get("downloads"),
                "likes": j.get("likes"), "pipeline_tag": j.get("pipeline_tag"),
                "license": [t for t in j.get("tags", []) if t.startswith("license:")],
                "files": [s.get("rfilename") for s in j.get("siblings", [])], "tags": j.get("tags", [])[:25],
                "cardData": j.get("cardData")}
    if name.startswith("hf indo"):
        return {"status": 200, "models": [{"id": m.get("id"), "downloads": m.get("downloads"), "likes": m.get("likes"),
                                            "lastModified": m.get("lastModified") or m.get("createdAt"),
                                            "pipeline_tag": m.get("pipeline_tag")} for m in r.json()]}
    if name.startswith("pypi"):
        j = r.json()
        info = j["info"]
        files = j["urls"]
        sel = [f for f in files if ("cp312" in f["filename"] and ("manylinux" in f["filename"] and "x86_64" in f["filename"] or "win_amd64" in f["filename"])) or f["filename"].endswith("none-any.whl")]
        return {"status": 200, "version": info["version"], "requires_python": info.get("requires_python"),
                "license": info.get("license_expression") or (info.get("license") or "")[:60],
                "upload_time": files[0]["upload_time"] if files else None,
                "files": [(f["filename"], round(f["size"] / 1e6, 1)) for f in sel][:6],
                "requires_dist_count": len(info.get("requires_dist") or [])}
    if name.startswith("pytorch"):
        txt = r.text
        import re
        names = re.findall(r'>(torch-[^<]+cp312[^<]+(?:manylinux|win)[^<]+\.whl)<', txt)
        return {"status": 200, "cp312_cpu_wheels_tail": names[-6:]}
    return {"status": r.status_code}


def main():
    out = {}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as c:
        for name, url in URLS:
            t0 = time.perf_counter()
            try:
                r = c.get(url)
                out[name] = {"url": url, "latency_ms": int((time.perf_counter() - t0) * 1000), **summarize(name, r)}
            except Exception as e:  # noqa: BLE001
                out[name] = {"url": url, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    (OUT / "reach_check.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False)[:9000])


if __name__ == "__main__":
    main()
