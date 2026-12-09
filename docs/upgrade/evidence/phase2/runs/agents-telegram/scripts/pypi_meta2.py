"""Second batch of PyPI metadata: transitive packages that matter for the decision."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pypi_meta import OUT, fetch  # noqa: E402

PACKAGES = [
    ("httpx2", None),
    ("httpcore", None),
    ("mcp-types", None),
    ("fastmcp-slim", None),
    ("genai-prices", None),
    ("langchain-protocol", None),
    ("google-auth", None),
    ("aiolimiter", None),
    ("magic-filter", None),
    ("aiofiles", None),
    ("redisvl", None),
    ("tenacity", None),
    ("kaleido", None),
    ("plotly", None),
]


def main() -> int:
    results = []
    for name, version in PACKAGES:
        try:
            r = fetch(name, version)
        except Exception as exc:  # noqa: BLE001
            r = {"name": name, "version": version, "error": f"{type(exc).__name__}: {exc}"}
        results.append(r)
    lines = ["# PyPI metadata batch 2", ""]
    for r in results:
        if "error" in r:
            lines.append(f"## {r['name']}: ERROR {r['error']}")
            continue
        lines.append(f"## {r['name']} {r['version']} (uploaded {r['upload_time']})")
        lines.append(f"- requires_python: {r['requires_python']}; license_expression: {r['license_expression']!r}; license: {r['license'][:60]!r}")
        lines.append(f"- classifiers: {r['classifiers']}")
        lines.append(f"- home/urls: {r['home']}")
        lines.append("- requires_dist: " + "; ".join(d for d in r["requires_dist"] if "extra ==" not in d))
        lines.append("")
    (OUT / "pypi_meta2.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    # httpx2 summary/description head for identification
    with urllib.request.urlopen("https://pypi.org/pypi/httpx2/json", timeout=30) as resp:  # noqa: S310
        info = json.load(resp)["info"]
    head = (info.get("summary") or "") + "\n" + (info.get("description") or "")[:1500]
    (OUT / "httpx2_description_head.txt").write_text(head, encoding="utf-8")
    print("---- httpx2 summary/description head ----")
    print(head)
    return 0


if __name__ == "__main__":
    sys.exit(main())
