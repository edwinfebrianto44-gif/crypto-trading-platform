"""Offline smoke test: Gemini generateContent with plain httpx 0.29.0 (project pin) + pydantic 2.14.4, no SDK.

Covers JSON-schema output, thinkingLevel, 429 RetryInfo parsing, 503 retry, 400 classification (e.g. a model
that rejects thinkingLevel=minimal), truncated/invalid JSON and safety blocks. Fake key, MockTransport only.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

BASE = "https://generativelanguage.googleapis.com/v1beta"


class TradeIntent(BaseModel):
    intent: Literal["beli", "jual", "lainnya"]
    asset: str | None = Field(description="Ticker kripto, mis. BTC")
    amount_idr: int | None = Field(description="Nominal total dalam rupiah")
    quantity: float | None = Field(description="Jumlah koin bila disebut")
    price_idr: int | None = Field(description="Harga per koin dalam rupiah bila disebut")


class GeminiTransient(Exception):
    def __init__(self, msg: str, retry_after_s: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after_s = retry_after_s


class GeminiPermanent(Exception):
    pass


def _retry_delay(body: dict) -> float | None:
    for d in (body.get("error") or {}).get("details") or []:
        if str(d.get("@type", "")).endswith("google.rpc.RetryInfo"):
            m = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(d.get("retryDelay", "")))
            if m:
                return float(m.group(1))
    return None


async def generate_json(http: httpx.AsyncClient, key: str, model: str, system: str, text: str,
                        schema: type[BaseModel], thinking_level: str | None = "minimal") -> BaseModel:
    gen: dict = {"responseMimeType": "application/json", "responseJsonSchema": schema.model_json_schema(),
                 "temperature": 0, "maxOutputTokens": 256}
    if thinking_level:
        gen["thinkingConfig"] = {"thinkingLevel": thinking_level}
    payload = {"systemInstruction": {"parts": [{"text": system}]},
               "contents": [{"role": "user", "parts": [{"text": text}]}], "generationConfig": gen}
    try:
        r = await http.post(f"{BASE}/models/{model}:generateContent", json=payload, headers={"x-goog-api-key": key})
    except httpx.TransportError as exc:
        raise GeminiTransient(f"transport: {type(exc).__name__}") from None
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code in (429, 500, 503, 504):
        raise GeminiTransient(f"HTTP {r.status_code}", _retry_delay(body))
    if r.status_code != 200:
        raise GeminiPermanent(f"HTTP {r.status_code}: {(body.get('error') or {}).get('message', '')[:200]}")
    if (body.get("promptFeedback") or {}).get("blockReason"):
        raise GeminiPermanent(f"blocked: {body['promptFeedback']['blockReason']}")
    cand = (body.get("candidates") or [{}])[0]
    if cand.get("finishReason") not in (None, "STOP"):
        raise GeminiPermanent(f"finishReason={cand.get('finishReason')}")
    raw = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
    try:
        return schema.model_validate_json(raw)
    except ValidationError as exc:
        raise GeminiPermanent(f"invalid JSON from model: {exc.error_count()} errors") from None


async def with_retry(fn, attempts: int = 3):  # noqa: ANN001
    for i in range(attempts):
        try:
            return await fn()
        except GeminiTransient as exc:
            if i == attempts - 1:
                raise
            await asyncio.sleep(min(exc.retry_after_s or 0.05 * 2**i, 0.2))  # capped for the test
    return None


def ok(text: str, finish: str = "STOP") -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": text}]},
                                                     "finishReason": finish}], "modelVersion": "gemini-3.5-flash-lite"})


SCRIPT = [
    ("happy_after_429_then_503", [
        httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota",
                                            "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                         "retryDelay": "0.01s"}]}}),
        httpx.Response(503, json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "high demand"}}),
        ok(json.dumps({"intent": "beli", "asset": "BTC", "amount_idr": 10000, "quantity": None, "price_idr": None}))]),
    ("thinking_level_rejected_400", [
        httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                            "message": "Thinking level MINIMAL is not supported for this model."}})]),
    ("truncated_json", [ok('{"intent": "beli", "asset": "BT', finish="MAX_TOKENS")]),
    ("invalid_json_stop", [ok('{"intent": "beli", "asset": "BTC"}')]),
    ("prompt_blocked", [httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})]),
]


async def main() -> int:
    results: dict = {"httpx": httpx.__version__}
    sent: list[dict] = []
    for name, responses in SCRIPT:
        queue = list(responses)

        def handler(request: httpx.Request, queue=queue) -> httpx.Response:  # noqa: ANN001
            sent.append(json.loads(request.content))
            return queue.pop(0)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=httpx.Timeout(20.0)) as http:
            t0 = time.perf_counter()
            try:
                parsed = await with_retry(lambda: generate_json(http, "test-key-not-real", "gemini-3.5-flash-lite",
                                                                "Ekstrak transaksi.", "Saya membeli BTC Rp10.000",
                                                                TradeIntent))
                results[name] = {"ok": True, "parsed": parsed.model_dump(), "calls": len(responses) - len(queue)}
            except (GeminiPermanent, GeminiTransient) as exc:
                results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "calls": len(responses) - len(queue)}
            results[name]["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    results["request_generationConfig_keys"] = sorted(sent[0]["generationConfig"])
    results["request_thinkingConfig"] = sent[0]["generationConfig"]["thinkingConfig"]
    results["checks"] = {
        "retry_429_503_then_ok": results["happy_after_429_then_503"]["ok"] and results["happy_after_429_then_503"]["calls"] == 3,
        "400_is_permanent_no_retry": results["thinking_level_rejected_400"]["calls"] == 1,
        "truncated_rejected": results["truncated_json"]["ok"] is False,
        "schema_violation_rejected": results["invalid_json_stop"]["ok"] is False,
        "block_detected": "SAFETY" in results["prompt_blocked"].get("error", ""),
    }
    print(json.dumps(results, indent=1, ensure_ascii=False))
    return 0 if all(results["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
