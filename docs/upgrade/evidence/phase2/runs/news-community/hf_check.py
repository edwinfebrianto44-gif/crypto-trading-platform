"""HF metadata for candidate sentiment models (license, size, ONNX variants) + download throughput probe (20 MB range)."""
import json
import sys
import time
from pathlib import Path

import httpx

UA = "Mozilla/5.0 (compatible; ctp-research/0.1; personal non-commercial research)"
EV = Path(__file__).parent / "evidence"
MODELS = ["ProsusAI/finbert", "ElKulako/cryptobert", "w11wo/indonesian-roberta-base-sentiment-classifier",
          "mdhugol/indonesia-bert-sentiment-classification", "intanm/indonesian_financial_sentiment_analysis",
          "ayameRushia/bert-base-indonesian-1.5G-sentiment-analysis-smsa"]
SEARCH = ["finbert onnx", "cryptobert", "finbert-tone", "indonesian sentiment onnx"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    out = {"models": {}, "search": {}}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=60) as c:
        for m in MODELS:
            r = c.get(f"https://huggingface.co/api/models/{m}", params={"blobs": "true"})
            if r.status_code != 200:
                out["models"][m] = {"status": r.status_code}
                continue
            j = r.json()
            sib = {s["rfilename"]: s.get("size") for s in j.get("siblings", [])}
            weights = {k: round(v / 1e6, 1) for k, v in sib.items() if v and k.endswith((".safetensors", ".bin", ".onnx"))}
            card = j.get("cardData") or {}
            out["models"][m] = {"license": card.get("license") or [t for t in j.get("tags", []) if t.startswith("license:")],
                                "lastModified": j.get("lastModified"), "downloads": j.get("downloads"),
                                "base_model": card.get("base_model"), "weights_mb": weights,
                                "labels": (j.get("config") or {}).get("id2label") if isinstance(j.get("config"), dict) else None,
                                "model_type": (j.get("config") or {}).get("model_type") if isinstance(j.get("config"), dict) else None}
            print(m, json.dumps(out["models"][m], ensure_ascii=False))
        for q in SEARCH:
            r = c.get("https://huggingface.co/api/models", params={"search": q, "sort": "downloads", "direction": -1, "limit": 6})
            out["search"][q] = [(x.get("id"), x.get("downloads")) for x in r.json()] if r.status_code == 200 else r.status_code
            print("search", q, out["search"][q])
        # throughput probe
        url = "https://huggingface.co/ProsusAI/finbert/resolve/main/model.safetensors"
        t0 = time.perf_counter()
        n = 0
        with c.stream("GET", url, headers={"Range": "bytes=0-20999999"}) as r:
            for chunk in r.iter_bytes():
                n += len(chunk)
        dt = time.perf_counter() - t0
        out["throughput_probe"] = {"bytes": n, "seconds": round(dt, 1), "MB_per_s": round(n / 1e6 / dt, 2)}
        print("throughput", out["throughput_probe"])
    (EV / "hf_models.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
