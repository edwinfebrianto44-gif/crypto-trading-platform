"""Probe which Google endpoint accepts the Gemini key stored in the repo .env.

Usage (from the repo root, any OS):  python docs/upgrade/evidence/probe_gemini.py

Reads GEMINI_API_KEY from the environment or from <repo>/.env. The key is sent
in the x-goog-api-key header (never in the URL) and is redacted from every line
this script prints. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TIMEOUT = int(os.environ.get("PROBE_TIMEOUT", "25"))
PROMPT = "Reply with exactly one word: OK"
CANDIDATES = [
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
    "gemini-3-flash-preview",
]


def load_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    env = REPO / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("GEMINI_API_KEY="):
                return line.split("=", 1)[1].strip()
    sys.exit("GEMINI_API_KEY not found in environment or .env")


KEY = load_key()


def say(text: str) -> None:
    print(text.replace(KEY, "<redacted>"), flush=True)


def call(method: str, url: str, body: dict | None = None) -> tuple[int, dict | str, int]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("x-goog-api-key", KEY)
    req.add_header("Content-Type", "application/json")
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except Exception as exc:  # network / TLS / DNS
        return -1, f"{type(exc).__name__}: {exc}", int((time.monotonic() - start) * 1000)
    ms = int((time.monotonic() - start) * 1000)
    try:
        return status, json.loads(raw), ms
    except ValueError:
        return status, raw[:300], ms


def describe(status: int, payload: dict | str, ms: int) -> str:
    if isinstance(payload, str):
        return f"status={status} {ms}ms body={payload[:300]!r}"
    if "error" in payload:
        err = payload["error"]
        reason = ""
        for detail in err.get("details", []) or []:
            if detail.get("reason"):
                reason = f" reason={detail['reason']}"
                break
        return f"status={status} {ms}ms error={err.get('status')}{reason} msg={str(err.get('message'))[:220]!r}"
    if "candidates" in payload:
        parts = payload["candidates"][0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts).strip()
        usage = payload.get("usageMetadata", {})
        version = payload.get("modelVersion", "?")
        return (
            f"status={status} {ms}ms text={text[:60]!r} modelVersion={version} "
            f"tokens(in={usage.get('promptTokenCount')}, out={usage.get('candidatesTokenCount')}, "
            f"thoughts={usage.get('thoughtsTokenCount')})"
        )
    return f"status={status} {ms}ms keys={list(payload)[:8]}"


def generate_body() -> dict:
    return {
        "contents": [{"role": "user", "parts": [{"text": PROMPT}]}],
        "generationConfig": {"maxOutputTokens": 32, "temperature": 0},
    }


PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["buy", "sell", "query_portfolio", "query_capital", "unknown"]},
        "asset": {"type": "string", "nullable": True},
        "amount_idr": {"type": "number", "nullable": True},
        "quantity": {"type": "number", "nullable": True},
        "price_idr": {"type": "number", "nullable": True},
        "partial": {"type": "boolean"},
    },
    "required": ["intent", "asset", "amount_idr", "quantity", "price_idr", "partial"],
}
PARSE_CASES = [
    "Saya membeli BTC Rp10.000",
    "Saya menjual sebagian BTC",
    "beli eth 25rb di harga 52jt",
    "Berapa total modal saya?",
]


def structured(model: str, thinking: dict | None) -> None:
    """Indonesian free-text -> JSON, the main LLM use case (one request per case)."""
    for text in PARSE_CASES:
        body = {
            "systemInstruction": {
                "parts": [
                    {
                        "text": "Extract a crypto portfolio intent from Indonesian text. "
                        "Never guess numbers that are not in the text; use null."
                    }
                ]
            },
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 256,
                "responseMimeType": "application/json",
                "responseSchema": PARSE_SCHEMA,
                **({"thinkingConfig": thinking} if thinking else {}),
            },
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        status, payload, ms = call("POST", url, body)
        if status == 200 and isinstance(payload, dict) and "candidates" in payload:
            parts = payload["candidates"][0].get("content", {}).get("parts", [])
            say(f"{model} {ms}ms {text!r} -> {''.join(p.get('text', '') for p in parts).strip()}")
        else:
            say(f"{model} {text!r} -> {describe(status, payload, ms)}")


def main() -> None:
    say(f"key shape: prefix={KEY[:3]!r} length={len(KEY)}")
    if "--structured" in sys.argv:
        say("\n[D] Structured JSON extraction (Indonesian)")
        structured("gemini-3.5-flash-lite", {"thinkingLevel": "minimal"})
    if "--flash" in sys.argv:
        # gemini-3.8-flash rejects thinkingLevel=minimal (HTTP 400), so use low.
        say("\n[E] Free Flash model reachability (one request)")
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
        body = generate_body()
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "low"}
        body["generationConfig"]["maxOutputTokens"] = 512
        say(f"gemini-3.8-flash: {describe(*call('POST', url, body))}")
    if "--structured" in sys.argv or "--flash" in sys.argv:
        return

    say("\n[A] Gemini Developer API (generativelanguage.googleapis.com) - list models")
    status, payload, ms = call("GET", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200")
    available: list[str] = []
    if status == 200 and isinstance(payload, dict):
        for model in payload.get("models", []):
            if "generateContent" in model.get("supportedGenerationMethods", []):
                available.append(model["name"].removeprefix("models/"))
        say(f"status=200 {ms}ms generateContent models ({len(available)}): {', '.join(sorted(available))}")
    else:
        say(describe(status, payload, ms))

    say("\n[B] Gemini Developer API - generateContent")
    for model in CANDIDATES:
        if available and model not in available:
            say(f"{model}: not listed, skipped")
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        say(f"{model}: {describe(*call('POST', url, generate_body()))}")

    say("\n[C] Vertex AI express mode (aiplatform.googleapis.com) - generateContent")
    for model in CANDIDATES:
        url = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent"
        say(f"{model}: {describe(*call('POST', url, generate_body()))}")


if __name__ == "__main__":
    main()
