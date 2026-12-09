"""CPU feasibility benchmark for transformer sentiment models (FinBERT, CryptoBERT, Indonesian RoBERTa) with
PyTorch and with ONNX Runtime int8 (dynamic quantization). Models are read from the local HF cache only.
Run: set HF_HOME=...\\hf_cache ; v-nlp\\Scripts\\python.exe nlp_bench.py
Thread counts 2 and 4 are used to approximate the 2C/4T laptop; the dev PC CPU is much faster per core
(Intel Core 5 210H), so absolute times on the Z480 will be higher (see SECTION.md for the estimate)."""
from __future__ import annotations

import gc
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import psutil

BASE = Path(__file__).parent
EV = BASE / "evidence"
ONNX_DIR = BASE / "onnx_models"
ONNX_DIR.mkdir(exist_ok=True)
PROC = psutil.Process()
MODELS = {
    "finbert": "ProsusAI/finbert",
    "cryptobert": "ElKulako/cryptobert",
    "indo_roberta": "w11wo/indonesian-roberta-base-sentiment-classifier",
}


def rss_mb() -> float:
    return round(PROC.memory_info().rss / 1e6, 1)


def norm_label(lbl: str) -> str:
    l = lbl.lower()
    if l.startswith(("pos", "bull")):
        return "pos"
    if l.startswith(("neg", "bear")):
        return "neg"
    return "neu"


def load_texts():
    items = json.loads((EV / "headlines_today.json").read_text(encoding="utf-8"))
    en = [i["title"] for i in items if i["lang"] == "en"]
    idn = [i["title"] for i in items if i["lang"] == "id"]
    en100 = (en * 2)[:100]
    id100 = (idn * 2)[:100]
    labeled = json.loads((EV / "headlines_labeled.json").read_text(encoding="utf-8"))
    return en100, id100, labeled


def bench_torch(name: str, repo: str, texts: list[str], labeled: list[dict] | None, threads: list[int]) -> dict:
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    res: dict = {"repo": repo}
    gc.collect()
    r0 = rss_mb()
    t0 = time.perf_counter()
    tok = AutoTokenizer.from_pretrained(repo, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(repo, local_files_only=True)
    model.eval()
    res["load_s"] = round(time.perf_counter() - t0, 2)
    res["rss_after_load_mb"] = rss_mb()
    res["rss_delta_load_mb"] = round(res["rss_after_load_mb"] - r0, 1)
    res["params_m"] = round(sum(p.numel() for p in model.parameters()) / 1e6, 1)
    id2label = model.config.id2label
    res["labels"] = id2label

    def predict(batch: list[str]):
        enc = tok(batch, padding=True, truncation=True, max_length=64, return_tensors="pt")
        with torch.inference_mode():
            return model(**enc).logits

    for th in threads:
        torch.set_num_threads(th)
        predict(texts[:16])  # warm-up
        best = None
        for _ in range(2):
            t1 = time.perf_counter()
            for i in range(0, len(texts), 16):
                predict(texts[i:i + 16])
            dt = time.perf_counter() - t1
            best = dt if best is None else min(best, dt)
        res[f"torch_{th}t_100_headlines_s"] = round(best, 2)
        t2 = time.perf_counter()
        for t in texts[:20]:
            predict([t])
        res[f"torch_{th}t_single_ms_avg"] = round((time.perf_counter() - t2) / 20 * 1000, 1)
    res["rss_peak_after_infer_mb"] = rss_mb()
    if labeled is not None:
        logits = predict([r["title"] for r in labeled])
        preds = [norm_label(id2label[int(i)]) for i in logits.argmax(-1)]
        ok = sum(p == r["expected"] for p, r in zip(preds, labeled))
        res["accuracy_30_vs_manual"] = round(ok / len(labeled), 3)
        res["preds_30"] = [{"title": r["title"][:90], "expected": r["expected"], "pred": p} for p, r in zip(preds, labeled)]
    else:
        logits = predict(texts[:10])
        res["preds_id_sample"] = [{"title": t[:90], "pred": id2label[int(i)]} for t, i in zip(texts[:10], logits.argmax(-1))]
    # ONNX export (for the ONNX Runtime run); dev-time only.
    onnx_path = ONNX_DIR / f"{name}.onnx"
    if not onnx_path.exists():
        enc = tok(texts[:2], padding=True, truncation=True, max_length=64, return_tensors="pt")
        try:
            torch.onnx.export(model, (enc["input_ids"], enc["attention_mask"]), str(onnx_path),
                              input_names=["input_ids", "attention_mask"], output_names=["logits"],
                              dynamic_axes={"input_ids": {0: "b", 1: "s"}, "attention_mask": {0: "b", 1: "s"}, "logits": {0: "b"}},
                              opset_version=17, dynamo=False)
            res["onnx_export"] = "ok (dynamo=False)"
        except Exception as e:  # noqa: BLE001
            res["onnx_export_error"] = f"{type(e).__name__}: {e}"[:300]
    del model
    gc.collect()
    return res


def bench_onnx(name: str, repo: str, texts: list[str], labeled: list[dict] | None, threads: list[int]) -> dict:
    import onnxruntime as ort
    from transformers import AutoConfig, AutoTokenizer

    src = ONNX_DIR / f"{name}.onnx"
    q = ONNX_DIR / f"{name}.int8.onnx"
    res: dict = {}
    if not src.exists():
        return {"error": "no onnx export"}
    if not q.exists():
        from onnxruntime.quantization import QuantType, quantize_dynamic
        quantize_dynamic(str(src), str(q), weight_type=QuantType.QInt8)
    res["fp32_mb"] = round(src.stat().st_size / 1e6, 1) + round(sum(p.stat().st_size for p in ONNX_DIR.glob(f"{name}.onnx.data")) / 1e6, 1)
    res["int8_mb"] = round(q.stat().st_size / 1e6, 1)
    tok = AutoTokenizer.from_pretrained(repo, local_files_only=True)
    id2label = AutoConfig.from_pretrained(repo, local_files_only=True).id2label
    for th in threads:
        so = ort.SessionOptions()
        so.intra_op_num_threads = th
        so.inter_op_num_threads = 1
        gc.collect()
        r0 = rss_mb()
        t0 = time.perf_counter()
        sess = ort.InferenceSession(str(q), so, providers=["CPUExecutionProvider"])
        res[f"int8_load_s_{th}t"] = round(time.perf_counter() - t0, 2)
        res[f"int8_rss_delta_mb_{th}t"] = round(rss_mb() - r0, 1)

        def predict(batch):
            enc = tok(batch, padding=True, truncation=True, max_length=64, return_tensors="np")
            return sess.run(["logits"], {"input_ids": enc["input_ids"].astype(np.int64), "attention_mask": enc["attention_mask"].astype(np.int64)})[0]

        predict(texts[:16])
        best = None
        for _ in range(2):
            t1 = time.perf_counter()
            for i in range(0, len(texts), 16):
                predict(texts[i:i + 16])
            dt = time.perf_counter() - t1
            best = dt if best is None else min(best, dt)
        res[f"ort_int8_{th}t_100_headlines_s"] = round(best, 2)
        if labeled is not None and th == threads[-1]:
            lg = predict([r["title"] for r in labeled])
            preds = [norm_label(id2label[int(i)]) for i in lg.argmax(-1)]
            res["int8_accuracy_30_vs_manual"] = round(sum(p == r["expected"] for p, r in zip(preds, labeled)) / len(labeled), 3)
        del sess
    return res


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    import platform

    import onnxruntime
    import torch
    import transformers
    en100, id100, labeled = load_texts()
    out = {"env": {"python": platform.python_version(), "torch": torch.__version__, "transformers": transformers.__version__,
                   "onnxruntime": onnxruntime.__version__, "cpu_count": os.cpu_count(),
                   "torch_cpu_capability": getattr(torch.backends.cpu, "get_cpu_capability", lambda: "n/a")()}}
    print(out["env"])
    which = sys.argv[1:] or list(MODELS)
    for name in which:
        repo = MODELS[name]
        texts = id100 if name == "indo_roberta" else en100
        lab = None if name == "indo_roberta" else labeled
        out[name] = {"torch": bench_torch(name, repo, texts, lab, [2, 4])}
        print(name, "torch", json.dumps({k: v for k, v in out[name]["torch"].items() if k not in ("preds_30", "labels")}, ensure_ascii=False))
        try:
            out[name]["onnx"] = bench_onnx(name, repo, texts, lab, [2, 4])
        except Exception as e:  # noqa: BLE001
            out[name]["onnx"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        print(name, "onnx", json.dumps(out[name]["onnx"], ensure_ascii=False))
        (EV / "nlp_bench.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
