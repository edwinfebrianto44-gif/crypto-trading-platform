"""VADER on 30 real crypto/market headlines fetched today (evidence/headlines_today.json) + 5 Indonesian headlines.
Expected labels are the researcher's manual judgement of short-term crypto-market tone (pos/neu/neg) and
relevance (is it about crypto at all). They are subjective; the point is to show VADER's failure modes.
Run with: v-vader\\Scripts\\python.exe vader_test.py"""
import json
import sys
import time
from pathlib import Path

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

EV = Path(__file__).parent / "evidence"
# index in headlines_today.json -> (expected tone, crypto-relevant?)
EXPECTED = {
    0: ("pos", True), 1: ("pos", True), 2: ("neg", True), 3: ("neu", True), 4: ("pos", True), 5: ("neg", True),
    6: ("pos", True), 7: ("neu", True), 8: ("neg", True), 9: ("pos", True), 25: ("neg", True), 26: ("neg", True),
    27: ("neg", True), 28: ("neu", True), 29: ("neg", True), 30: ("neg", True), 35: ("neu", False), 36: ("neu", False),
    37: ("neu", False), 38: ("neu", False), 39: ("neu", False), 40: ("neg", False), 41: ("neu", False), 42: ("neg", True),
    43: ("neu", False), 65: ("neu", False), 66: ("neu", True), 67: ("neg", True), 68: ("neg", True), 69: ("neu", True),
}


def label(c: float) -> str:
    return "pos" if c >= 0.05 else "neg" if c <= -0.05 else "neu"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    items = json.loads((EV / "headlines_today.json").read_text(encoding="utf-8"))
    an = SentimentIntensityAnalyzer()
    rows, correct, conf = [], 0, {}
    t0 = time.perf_counter()
    for i, (exp, rel) in EXPECTED.items():
        t = items[i]["title"]
        s = an.polarity_scores(t)
        got = label(s["compound"])
        ok = got == exp
        correct += ok
        conf[(exp, got)] = conf.get((exp, got), 0) + 1
        rows.append({"idx": i, "source": items[i]["source"], "title": t, "expected": exp, "crypto_relevant": rel,
                     "vader_compound": s["compound"], "vader_label": got, "match": ok})
    dt_ms = (time.perf_counter() - t0) * 1000
    indo = [it for it in items if it["lang"] == "id"][:5]
    indo_rows = [{"title": it["title"], "vader_compound": an.polarity_scores(it["title"])["compound"]} for it in indo]
    res = {"n": len(rows), "accuracy_3class": round(correct / len(rows), 3), "ms_total_30": round(dt_ms, 1),
           "confusion_expected_to_vader": {f"{a}->{b}": n for (a, b), n in sorted(conf.items())},
           "relevance_note": f"{sum(1 for r in rows if not r['crypto_relevant'])} of {len(rows)} headlines are not about crypto; VADER cannot tell",
           "rows": rows, "indonesian": indo_rows}
    (EV / "vader_result.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    (EV / "headlines_labeled.json").write_text(json.dumps([{k: r[k] for k in ("idx", "source", "title", "expected", "crypto_relevant")} for r in rows], indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=1, ensure_ascii=False))
    print("\nMISMATCHES:")
    for r in rows:
        if not r["match"]:
            print(f"  exp={r['expected']} vader={r['vader_label']} ({r['vader_compound']:+.3f}) | {r['title']}")


if __name__ == "__main__":
    main()
