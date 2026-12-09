"""Classify the 30 labelled public headlines with Gemini Flash-Lite in ONE request (batch + JSON schema).

Usage (repo root):  python docs/upgrade/evidence/phase2/gemini_headlines.py
Reads GEMINI_API_KEY from the environment or the repo .env (never printed). Headlines come from
runs/news-community/evidence/headlines_labeled.json (reference labels were written by the research
sub-agent, not by a human, so the accuracy below is indicative only). Writes results/gemini_headlines.md.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import Counter

from common import HERE, REPO, save_text

MODEL = "gemini-3.5-flash-lite"
LABELS = HERE / "runs" / "news-community" / "evidence" / "headlines_labeled.json"


def load_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and (REPO / ".env").exists():
        for line in (REPO / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("GEMINI_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        sys.exit("GEMINI_API_KEY not found")
    return key


def main() -> None:
    key = load_key()
    rows = json.loads(LABELS.read_text(encoding="utf-8"))
    listing = "\n".join(f"{r['idx']}. {r['title']}" for r in rows)
    schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "idx": {"type": "integer"},
                "sentiment": {"type": "string", "enum": ["pos", "neg", "neu"]},
                "crypto_relevant": {"type": "boolean"},
            },
            "required": ["idx", "sentiment", "crypto_relevant"],
        },
    }
    body = {
        "systemInstruction": {"parts": [{"text": (
            "For each numbered news headline, give the likely short-term sentiment for crypto markets "
            "(pos, neg or neu) and whether it is relevant to crypto markets. Judge only the headline text; "
            "if the direction is unclear, answer neu.")}]},
        "contents": [{"role": "user", "parts": [{"text": listing}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 4096, "responseMimeType": "application/json",
                             "responseSchema": schema, "thinkingConfig": {"thinkingLevel": "minimal"}},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        sys.exit(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}")
    ms = int((time.monotonic() - start) * 1000)
    text = "".join(p.get("text", "") for p in payload["candidates"][0]["content"]["parts"])
    answers = {a["idx"]: a for a in json.loads(text)}
    usage = payload.get("usageMetadata", {})
    hits = sum(1 for r in rows if answers.get(r["idx"], {}).get("sentiment") == r["expected"])
    rel_hits = sum(1 for r in rows if answers.get(r["idx"], {}).get("crypto_relevant") == r["crypto_relevant"])
    confusion = Counter(f"{r['expected']}->{answers.get(r['idx'], {}).get('sentiment', '?')}" for r in rows)
    lines = [
        "# Gemini Flash-Lite: klasifikasi 30 judul berita dalam satu request",
        "",
        f"Model `{MODEL}` (modelVersion `{payload.get('modelVersion')}`), 1 request, {ms} ms, token input "
        f"{usage.get('promptTokenCount')}, output {usage.get('candidatesTokenCount')}.",
        f"Jawaban diterima untuk {len(answers)}/{len(rows)} judul.",
        "",
        f"- Sentimen sama dengan label referensi: {hits}/{len(rows)} ({100 * hits / len(rows):.0f}%)",
        f"- Relevansi kripto sama dengan label referensi: {rel_hits}/{len(rows)}",
        f"- Matriks (label -> Gemini): {dict(sorted(confusion.items()))}",
        "",
        "Label referensi dibuat oleh sub-agent riset (bukan manusia), sampel 30: angka ini indikatif.",
        "Pembanding pada sampel yang sama (runs/news-community/evidence): VADER 40%, FinBERT torch 57%,",
        "FinBERT ONNX int8 40%, CryptoBERT 33%.",
    ]
    save_text("gemini_headlines.md", "\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
