"""Read license metadata + license files + key Requires-Dist pins from installed dist-info (offline)."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent
TARGETS = {
    "v-feedparser": ["feedparser", "feedparser_sgmllib"], "v-trafilatura": ["trafilatura", "courlan", "htmldate", "dateparser"],
    "v-newspaper4k": ["newspaper4k", "frostwork", "tldextract"], "v-gdeltdoc": ["gdeltdoc"], "v-vader": ["vaderSentiment"],
    "v-atproto": ["atproto", "libipld"], "v-asyncpraw": ["asyncpraw", "asyncprawcore"], "v-telethon": ["Telethon", "telethon"],
    "v-pytrends": ["pytrends"],
}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    out = {}
    for venv, dists in TARGETS.items():
        sp = ROOT / venv / "Lib" / "site-packages"
        for d in dists:
            for di in sp.glob("*.dist-info"):
                if di.name.split("-")[0].lower().replace("-", "_") == d.lower().replace("-", "_"):
                    meta = (di / "METADATA").read_text(encoding="utf-8", errors="replace")
                    hdr = meta.split("\n\n", 1)[0]
                    lic = re.findall(r"^License(?:-Expression)?: (.*)$", hdr, re.M)
                    cls = re.findall(r"^Classifier: License :: (.*)$", hdr, re.M)
                    req = re.findall(r"^Requires-Dist: (.*)$", hdr, re.M)
                    home = re.findall(r"^(?:Home-page|Project-URL): (.*)$", hdr, re.M)
                    lic_files = [p for p in di.rglob("*") if p.is_file() and re.search(r"(LICEN[CS]E|COPYING|NOTICE)", p.name, re.I)]
                    first_lines = {p.name: " ".join(p.read_text(encoding="utf-8", errors="replace").split()[:40]) for p in lic_files[:3]}
                    out[di.name] = {"license_field": [l[:120] for l in lic], "classifiers": cls,
                                    "requires_dist": [r for r in req if "extra ==" not in r][:20],
                                    "urls": home[:6], "license_files_head": first_lines}
                    print(di.name, json.dumps(out[di.name], ensure_ascii=False)[:1500])
    (ROOT / "evidence" / "license_check.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
