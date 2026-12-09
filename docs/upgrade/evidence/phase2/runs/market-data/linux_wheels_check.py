"""Check on PyPI that every resolved dependency has a wheel usable on the Docker target
(CPython 3.12, Linux x86_64 glibc) - or is pure Python. Also greps orjson/numpy docs for CPU baseline notes.

Output: linux_wheels_check_output.json
"""

from __future__ import annotations

import json
import re

import httpx

CCXT_DEPS = {
    "ccxt": "4.5.96", "aiohttp": "3.14.5", "aiohttp-fast-zlib": "0.3.0", "aiohappyeyeballs": "2.7.1",
    "aiosignal": "1.4.0", "attrs": "26.1.0", "certifi": "2026.11.20", "cffi": "2.0.0", "charset-normalizer": "3.4.7",
    "coincurve": "21.0.0", "cryptography": "50.0.2", "frozenlist": "1.8.0", "idna": "3.18", "multidict": "6.9.1",
    "orjson": "3.13.0", "propcache": "0.5.2", "pycparser": "3.0", "requests": "2.34.2", "typing-extensions": "4.16.0",
    "urllib3": "2.8.0", "uvloop": "0.22.1", "yarl": "1.25.1", "zlib-ng": "1.0.0",
}
YF_DEPS = {
    "yfinance": "1.8.0", "pandas": "3.1.2", "numpy": "2.5.5", "curl-cffi": "0.17.0", "lxml": "6.2.1",
    "peewee": "4.5.3", "protobuf": "7.36.2", "beautifulsoup4": "4.15.0", "platformdirs": "4.14.10",
    "python-dateutil": "4.0.0", "pytz": "2026.6", "websockets": "17.4",
}


def linux_ok(files: list[dict]) -> tuple[str, list[str]]:
    names = [f["filename"] for f in files if f["packagetype"] == "bdist_wheel"]
    pure = [n for n in names if n.endswith("-none-any.whl")]
    lin = [n for n in names if "x86_64" in n and ("manylinux" in n) and re.search(r"-(cp312|cp3\d+-abi3|cp310-abi3|cp39-abi3|cp38-abi3|cp37-abi3|cp36-abi3)-", n)]
    if pure:
        return "pure", pure[:1]
    if lin:
        return "cp312/abi3 manylinux x86_64", lin[:2]
    sdist = [f["filename"] for f in files if f["packagetype"] == "sdist"]
    return "NO linux wheel (sdist only)" if sdist else "NO files", (sdist[:1] or names[:3])


def main() -> None:
    out: dict[str, object] = {}
    with httpx.Client(timeout=30.0) as http:
        for group, deps in (("ccxt", CCXT_DEPS), ("yfinance", YF_DEPS)):
            res = {}
            for name, ver in deps.items():
                r = http.get(f"https://pypi.org/pypi/{name}/{ver}/json")
                if r.status_code != 200:
                    res[name] = {"version": ver, "status": r.status_code}
                    continue
                j = r.json()
                kind, sample = linux_ok(j["urls"])
                res[name] = {"version": ver, "linux": kind, "sample": sample, "uploaded": j["urls"][0]["upload_time"][:10] if j["urls"] else None,
                             "license": j["info"].get("license_expression") or (j["info"].get("license") or "")[:40]}
            out[group] = res
        for name in ("orjson", "numpy"):
            desc = http.get(f"https://pypi.org/pypi/{name}/json").json()["info"].get("description") or ""
            hits = sorted({m.strip() for m in re.findall(r"[^.\n]{0,120}(?:AVX2?|x86-64-v\d|SSE4|baseline)[^.\n]{0,120}", desc)})[:6]
            out[f"{name}_cpu_notes"] = hits
    with open("linux_wheels_check_output.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    for group in ("ccxt", "yfinance"):
        print(f"== {group}")
        for name, v in out[group].items():  # type: ignore[union-attr]
            print(f"  {name}=={v.get('version')}: {v.get('linux', v.get('status'))}  uploaded={v.get('uploaded')} license={v.get('license')}")
    print("orjson cpu notes:", out["orjson_cpu_notes"])
    print("numpy cpu notes:", out["numpy_cpu_notes"])


if __name__ == "__main__":
    main()
