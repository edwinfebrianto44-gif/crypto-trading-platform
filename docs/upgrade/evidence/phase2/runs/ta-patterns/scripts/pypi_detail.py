"""Detail checks on PyPI: all release keys of pandas-ta (incl. versions without files),
TA-Lib 0.8.4 file list (platform coverage) and license metadata."""
import json
import urllib.request


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


pt = get("https://pypi.org/pypi/pandas-ta/json")
print("pandas-ta release keys:", list(pt["releases"].keys()))
print("pandas-ta files per release:", {k: len(v) for k, v in pt["releases"].items()})
print("pandas-ta author:", pt["info"].get("author"), pt["info"].get("author_email"))
print("pandas-ta maintainer:", pt["info"].get("maintainer"), pt["info"].get("maintainer_email"))
print("pandas-ta license:", repr(pt["info"].get("license")), pt["info"].get("license_expression"), [c for c in pt["info"]["classifiers"] if "icense" in c])
print("pandas-ta description head:\n", (pt["info"].get("description") or "")[:1500])
print("vulns field:", pt.get("vulnerabilities"))

tl = get("https://pypi.org/pypi/TA-Lib/0.8.4/json")
files = [f["filename"] for f in tl["urls"]]
print("\nTA-Lib 0.8.4 files:")
for f in files:
    if "cp312" in f or f.endswith(".tar.gz"):
        size = next(x["size"] for x in tl["urls"] if x["filename"] == f)
        print(f"  {f}  {size/1e6:.2f} MB")
print("TA-Lib license:", repr(tl["info"].get("license")), tl["info"].get("license_expression"), [c for c in tl["info"]["classifiers"] if "icense" in c])
print("TA-Lib classifiers:", tl["info"]["classifiers"])
print("TA-Lib vulns:", tl.get("vulnerabilities"))
