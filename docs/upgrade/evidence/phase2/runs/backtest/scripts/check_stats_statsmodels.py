"""Cross-check the in-house Wilson interval and Benjamini-Hochberg against statsmodels 0.15.0."""
from __future__ import annotations

import json
import time

T0 = time.perf_counter()
import numpy as np  # noqa: E402
import statsmodels  # noqa: E402
from statsmodels.stats.multitest import multipletests  # noqa: E402
from statsmodels.stats.proportion import proportion_confint  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
cases = [(4, 12), (24, 126), (9, 39), (59, 126), (220, 400), (0, 5), (5, 5)]
wil = []
for k, n in cases:
    a = es.wilson(k, n)
    b = proportion_confint(k, n, alpha=0.05, method="wilson")
    wil.append({"k": k, "n": n, "inhouse": a, "statsmodels": [float(b[0]), float(b[1])],
                "max_abs_diff": float(max(abs(a[0] - b[0]), abs(a[1] - b[1])))})
zoo = json.load(open(es.ROOT / "outputs" / "es_pattern_zoo.json"))
p = np.array([r["is"]["p"] for r in zoo])
ours = {q: es.bh_reject(p, q) for q in (0.05, 0.10)}
sm = {q: multipletests(p, alpha=q, method="fdr_bh")[0] for q in (0.05, 0.10)}
out = {"statsmodels": statsmodels.__version__, "wilson": wil,
       "bh_equal_q05": bool(np.array_equal(ours[0.05], sm[0.05])), "bh_equal_q10": bool(np.array_equal(ours[0.10], sm[0.10])),
       "bh_rejections_q05": int(sm[0.05].sum()), "bh_rejections_q10": int(sm[0.10].sum()),
       "bonferroni_rejections_a05": int(multipletests(p, alpha=0.05, method="bonferroni")[0].sum()),
       "timing_s": {"import": round(T_IMPORT, 3), "total": round(time.perf_counter() - T0, 3)},
       "peak_rss_mib": round(peak_rss_mib(), 1)}
json.dump(out, open(es.ROOT / "outputs" / "check_stats_statsmodels.json", "w"), indent=1)
print(json.dumps(out, indent=1))
