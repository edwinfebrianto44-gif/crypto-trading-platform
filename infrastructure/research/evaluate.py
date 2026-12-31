"""Walk-forward evaluation of probability models (docs/paper-trading/EVALUASI_PROBABILITAS.md).

python evaluate.py CACHE fit BARRIER   trains every model for one barrier and stores out-of-sample probabilities
python evaluate.py CACHE report        selects on 2022-23, judges on 2024-26, prints the tables as JSON lines
Needs numpy, scikit-learn, lightgbm and the files of fetch_data.py. Every fit sees only trades finished before it."""

import json, sys, warnings, numpy as np

warnings.filterwarnings("ignore")
A = ["BTC", "ETH", "BNB", "XRP", "SOL"]
C = sys.argv[1]
HR = 3600000
DAY = 86400000


def ms(s):
    return int(np.datetime64(s, "ms").astype("int64"))


BAR = [
    ("3/2/48", 0.03, 0.02, 48),
    ("3/3/48", 0.03, 0.03, 48),
    ("3/5/96", 0.03, 0.05, 96),
    ("5/3/96", 0.05, 0.03, 96),
    ("5/5/96", 0.05, 0.05, 96),
    ("8/4/168", 0.08, 0.04, 168),
    ("10/5/240", 0.10, 0.05, 240),
    ("vol 1.5/0.9/96", None, None, 96),
]
AJ = 0.999 * (1 - 0.0051) / (1.001 * 1.003)
COST = {
    "ajaib": AJ,
    "indodax": 0.999 * (1 - 0.0041) / (1.001 * 1.002),
    "stress": AJ * 0.997,
    "nol": 1.0,
}
DEV = (ms("2022-01-01"), ms("2024-01-01"))
TEST = (ms("2024-01-01"), ms("2026-12-31"))


def ema(x, n, k=None):
    o = np.empty(len(x))
    k = k or 2 / (n + 1)
    v = x[0]
    for i, z in enumerate(x.tolist()):
        v += k * (z - v)
        o[i] = v
    return o


def lag(x, n):
    return np.r_[np.full(n, np.nan), x[:-n]]


def roll(x, n, f):
    o = np.full(len(x), np.nan)
    o[n - 1 :] = f(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return o


def rsum(x, n):
    s = np.cumsum(np.r_[0, x])
    o = np.full(len(x), np.nan)
    o[n - 1 :] = s[n:] - s[:-n]
    return o


def load():
    D = {}
    fng = np.load(f"{C}/fng.npy")
    for a in A:
        t, o, h, l, c, v, nt, tb = np.load(f"{C}/full-{a}.npy").T
        pc = np.r_[c[0], c[:-1]]
        d = c - pc
        up, dn = ema(np.maximum(d, 0), 0, 1 / 14), ema(np.maximum(-d, 0), 0, 1 / 14)
        rsi = 100 * up / (up + dn + 1e-12)
        at = ema(np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc))), 0, 1 / 14) / c
        e50, e200, e1200 = ema(c, 50), ema(c, 200), ema(c, 1200)
        hi, lo = lag(roll(h, 48, np.max), 1), lag(roll(l, 48, np.min), 1)
        vr = v / (lag(rsum(v, 48) / 48, 1) + 1e-9)
        r = lambda n: np.log(c / lag(c, n))
        base = [r(n) / (at * n**0.5) for n in (1, 4, 24, 72, 168)] + [
            (rsi - 50) / 20,
            (c / e50 - 1) / at / 5,
            (c / e200 - 1) / at / 10,
            (c / e1200 - 1) / at / 20,
            (c / hi - 1) / at,
            (c / lo - 1) / at / 5,
            np.log(at * 100),
            np.log(vr + 0.01),
        ]
        j = np.searchsorted(fng[:, 0], t - DAY, side="right") - 1
        f = np.where(j >= 0, fng[np.maximum(j, 0), 1], np.nan)
        f7 = np.where(j >= 7, fng[np.maximum(j - 7, 0), 1], np.nan)
        hod = (t // HR % 24) / 24 * 2 * np.pi
        dow = (t // DAY % 7) / 7 * 2 * np.pi
        ext = [
            (tb / (v + 1e-9) - 0.5) * 10,
            (rsum(tb, 24) / (rsum(v, 24) + 1e-9) - 0.5) * 40,
            np.log((nt + 1) / (lag(rsum(nt, 48) / 48, 1) + 1)),
            np.log(at / (rsum(at, 720) / 720)),
            (f - 50) / 25,
            (f - f7) / 15,
            np.sin(hod),
            np.cos(hod),
            np.sin(dow),
            np.cos(dow),
            r(720) / (at * 720**0.5),
        ]
        D[a] = dict(
            t=t,
            o=o,
            h=h,
            l=l,
            c=c,
            at=at,
            rsi=rsi,
            hi=hi,
            vr=vr,
            e200=e200,
            e1200=e1200,
            r24=r(24),
            r168=r(168),
            base=base,
            ext=ext,
        )
    B = D["BTC"]
    for d in D.values():
        j = np.clip(
            np.searchsorted(B["t"], d["t"], side="right") - 1, 0, len(B["t"]) - 1
        )
        up = B["c"] / B["e1200"] - 1
        d["Fb"] = np.column_stack(d["base"] + [B["r24"][j] * 20]).clip(-5, 5)
        d["Fx"] = np.column_stack([d["Fb"]] + d["ext"] + [B["r168"][j] * 8]).clip(-5, 5)
        d["trend"] = np.where(up[j] > 0.02, 1, np.where(up[j] < -0.02, -1, 0))
        d["vol"] = d["at"] / 1.0
        del d["base"], d["ext"]
    return D


def outcomes(d, bar):
    _, tp, sl, H = bar
    n = len(d["o"])
    dv = np.clip(d["at"] * 24**0.5, 0.015, 0.09)
    TP = np.full(n, tp) if tp else 1.5 * dv
    SL = np.full(n, sl) if sl else 0.9 * dv
    e = np.r_[d["o"][1:], np.nan]
    g = np.full(n, np.nan)
    w = np.zeros(n, bool)
    x = np.full(n, n)
    live = ~np.isnan(e)
    for k in range(1, H + 1):
        i = np.flatnonzero(live[: n - k])
        q = i + k
        E = e[i]
        s = d["l"][q] <= E * (1 - SL[i])
        p = (d["h"][q] >= E * (1 + TP[i])) & ~s
        g[i[s]] = np.minimum(d["o"][q[s]], E[s] * (1 - SL[i[s]])) / E[s]
        g[i[p]] = 1 + TP[i[p]]
        w[i[p]] = True
        f = s | p
        x[i[f]] = q[f]
        live[i[f]] = False
        if k == H:
            z = ~f
            g[i[z]] = d["c"][q[z]] / E[z]
            x[i[z]] = q[z]
            live[i[z]] = False
    return g, w, x, TP, SL


def stack(D, bar):
    O = {a: outcomes(D[a], bar) for a in A}
    cat = lambda f: np.concatenate([f(a) for a in A])
    end = cat(lambda a: np.r_[D[a]["t"], np.inf][np.minimum(O[a][2], len(D[a]["t"]))])
    return (
        O,
        cat(lambda a: D[a]["t"]),
        cat(lambda a: O[a][0]),
        cat(lambda a: O[a][1]).astype(int),
        end,
    )


def clip(p):
    return np.clip(p, 1e-4, 1 - 1e-4)


def logit(p):
    p = clip(p)
    return np.log(p / (1 - p))


def fit(bi):
    from sklearn.linear_model import LogisticRegression as LR
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    from sklearn.ensemble import ExtraTreesClassifier
    from sklearn.neural_network import MLPClassifier
    from sklearn.isotonic import IsotonicRegression
    from lightgbm import LGBMClassifier

    D = load()
    O, T, G, Y, X = stack(D, BAR[bi])
    Fb = np.vstack([D[a]["Fb"] for a in A])
    Fx = np.vstack([D[a]["Fx"] for a in A])
    ok = ~np.isnan(Fx).any(1) & ~np.isnan(G)
    lg = lambda: LGBMClassifier(
        n_estimators=150,
        learning_rate=0.03,
        num_leaves=15,
        min_child_samples=1000,
        subsample=0.7,
        subsample_freq=1,
        colsample_bytree=0.7,
        reg_lambda=20,
        n_jobs=1,
        random_state=0,
        verbose=-1,
    )
    M = {
        "logistik-harga": (
            lambda: make_pipeline(StandardScaler(), LR(C=0.01, max_iter=300)),
            0,
        ),
        "logistik-lengkap": (
            lambda: make_pipeline(StandardScaler(), LR(C=0.01, max_iter=300)),
            1,
        ),
        "extratrees": (
            lambda: ExtraTreesClassifier(
                80, min_samples_leaf=300, max_features=0.4, n_jobs=1, random_state=0
            ),
            1,
        ),
        "lightgbm-harga": (lg, 0),
        "lightgbm-lengkap": (lg, 1),
        "mlp": (
            lambda: make_pipeline(
                StandardScaler(),
                MLPClassifier(
                    (24,),
                    alpha=5.0,
                    batch_size=1024,
                    learning_rate_init=0.002,
                    max_iter=8,
                    random_state=0,
                ),
            ),
            1,
        ),
    }
    P = {
        f"{m}|{k}": np.full(len(T), np.nan, np.float32)
        for m in M
        for k in ("mentah", "platt", "isotonic")
    }
    P["dasar|mentah"] = np.full(len(T), np.nan, np.float32)
    Rw, Ro = np.full(len(T), np.nan), np.full(len(T), np.nan)
    for q in range(10):
        a = ms(np.datetime64("2022-01") + np.timedelta64(6 * q, "M"))
        b = ms(np.datetime64("2022-01") + np.timedelta64(6 * q + 6, "M"))
        tr = np.flatnonzero(ok & (X < a))
        t0 = T[tr].min()
        cut = t0 + 0.8 * (a - t0)
        f1 = tr[X[tr] < cut]
        f1 = f1[(T[f1] // HR) % 3 == 0]
        ca = tr[T[tr] >= cut]
        ca = ca[(T[ca] // HR) % 2 == 0]
        te = np.flatnonzero(~np.isnan(Fx).any(1) & (T >= a) & (T < b))
        if not len(te):
            continue
        P["dasar|mentah"][te] = Y[tr].mean()
        Ro[te] = G[tr][Y[tr] == 0].mean()
        Rw[te] = G[tr][Y[tr] == 1].mean()
        for m, (mk, full) in M.items():
            F = Fx if full else Fb
            z = mk().fit(F[f1], Y[f1])
            pc, pt = z.predict_proba(F[ca])[:, 1], z.predict_proba(F[te])[:, 1]
            P[m + "|mentah"][te] = pt
            pl = LR(C=1e3).fit(logit(pc)[:, None], Y[ca])
            P[m + "|platt"][te] = pl.predict_proba(logit(pt)[:, None])[:, 1]
            P[m + "|isotonic"][te] = (
                IsotonicRegression(out_of_bounds="clip", y_min=0.01, y_max=0.99)
                .fit(pc, Y[ca])
                .predict(pt)
            )
        print(BAR[bi][0], "fold", q, len(f1), flush=True)
    for k in ("mentah", "platt", "isotonic"):
        P["gabungan|" + k] = np.mean(
            [
                P[f"{m}|{k}"]
                for m in ("logistik-lengkap", "extratrees", "lightgbm-lengkap", "mlp")
            ],
            axis=0,
        )
    np.savez(f"{C}/prob-{bi}.npz", Rw=Rw, Ro=Ro, **P)
    print("done", flush=True)


def auc(p, y):
    from scipy.stats import rankdata

    r = rankdata(p)
    n = y.sum()
    return float((r[y == 1].sum() - n * (n + 1) / 2) / (n * (len(y) - n)))


def calib(p, y, n=10):
    e = np.unique(np.quantile(p, np.linspace(0, 1, n + 1)))
    k = np.clip(np.searchsorted(e, p, side="right") - 1, 0, max(len(e) - 2, 0))
    t = [
        (int((k == i).sum()), float(p[k == i].mean()), float(y[k == i].mean()))
        for i in range(max(len(e) - 1, 1))
        if (k == i).any()
    ]
    return sum(c * abs(a - b) for c, a, b in t) / len(p), t


def trades(D, O, sig, span, cost):
    R = []
    for k, a in enumerate(A):
        t = D[a]["t"]
        g, _, x, _, _ = O[a]
        i, end = np.searchsorted(t, span)
        s = np.flatnonzero(sig[a][:end])
        while True:
            j = np.searchsorted(s, i)
            if j >= len(s) or np.isnan(g[s[j]]) or x[s[j]] >= end:
                break
            q = s[j]
            R.append(
                (t[q], t[x[q]], k, g[q] * cost - 1, D[a]["trend"][q], D[a]["at"][q])
            )
            i = x[q]
    return np.array(R) if R else np.zeros((0, 6))


def stats(R, span, boot=False):
    if not len(R):
        return dict(n=0, sharpe=0.0)
    nd = int((span[1] - span[0]) // DAY) + 1
    day = ((R[:, 1] - span[0]) // DAY).astype(int)
    r = R[:, 3]
    v = np.zeros(nd)
    for k in range(5):
        m = R[:, 2] == k
        v += np.exp(np.cumsum(np.bincount(day[m], np.log1p(r[m]), nd))) / 5
    q = np.diff(v) / v[:-1]
    pos, neg = r[r > 0].sum(), -r[r < 0].sum()
    qt = (R[:, 0] // (DAY * 91.3125)).astype(int)
    qs = [r[qt == z].sum() for z in np.unique(qt)]
    s = dict(
        n=len(r),
        ret=v[-1] - 1,
        win=(r > 0).mean(),
        exp=r.mean(),
        pf=pos / neg if neg > 0 else 99.0,
        dd=(1 - v / np.maximum.accumulate(np.r_[1, v])[1:]).max(),
        sharpe=q.mean() / q.std() * 365**0.5 if q.std() > 0 else 0.0,
        quarters=float(np.mean(np.array(qs) > 0)),
        nq=len(qs),
    )
    if boot:
        wk = (R[:, 0] // (7 * DAY)).astype(int)
        u, ix = np.unique(wk, return_inverse=True)
        S, N = np.bincount(ix, r), np.bincount(ix)
        rng = np.random.default_rng(0)
        z = rng.integers(0, len(u), (4000, len(u)))
        b = S[z].sum(1) / N[z].sum(1)
        s["ci"] = [float(np.quantile(b, 0.025)), float(np.quantile(b, 0.975))]
    return s


def report():
    D = load()
    off = np.cumsum([0] + [len(D[a]["t"]) for a in A])
    E = lambda kind, **k: print(
        json.dumps(dict(kind=kind, **k), default=float), flush=True
    )
    cand = []
    keep = {}
    split = lambda s: {a: s[off[i] : off[i + 1]] for i, a in enumerate(A)}
    for bi, bar in enumerate(BAR):
        O, T, G, Y, _ = stack(D, bar)
        Z = np.load(f"{C}/prob-{bi}.npz")
        TP = np.concatenate([O[a][3] for a in A])
        keep[bi] = (O, T, G, Y, Z, TP)
        lab = ~np.isnan(G)
        base = None
        for nm in Z.files:
            if nm in ("Rw", "Ro"):
                continue
            p = Z[nm]
            row = {}
            for w, sp in (("dev", DEV), ("test", TEST)):
                m = lab & ~np.isnan(p) & (T >= sp[0]) & (T < sp[1])
                br = float(((p[m] - Y[m]) ** 2).mean())
                b0 = float(((Z["dasar|mentah"][m] - Y[m]) ** 2).mean())
                row[w] = dict(
                    brier=br,
                    skill=1 - br / b0,
                    ece=calib(p[m], Y[m])[0],
                    auc=auc(p[m], Y[m]),
                )
            E("prob", bar=bar[0], model=nm, **row)
            if nm.startswith("dasar"):
                continue
            ev = (p * (1 + TP) + (1 - p) * Z["Ro"]) * AJ - 1
            for th in (0, 0.005, 0.01):
                s = split(np.nan_to_num(ev, nan=-1) > th)
                d = stats(trades(D, O, s, DEV, AJ), DEV)
                cand.append((d["sharpe"] if d["n"] >= 40 else -99, bi, nm, th, d, s))
        al = {a: np.ones(len(D[a]["t"]), bool) for a in A}
        E(
            "tanpa",
            bar=bar[0],
            dev=stats(trades(D, O, al, DEV, AJ), DEV),
            test=stats(trades(D, O, al, TEST, AJ), TEST),
            bruto=stats(trades(D, O, al, TEST, 1.0), TEST),
        )
    cand.sort(key=lambda z: -z[0])
    full = []
    for r, (sh, bi, nm, th, d, s) in enumerate(cand):
        t = stats(trades(D, keep[bi][0], s, TEST, AJ), TEST, r < 12)
        full.append((d, t))
        if r < 12:
            E("kandidat", rank=r + 1, bar=BAR[bi][0], model=nm, th=th, dev=d, test=t)
    ok = [(d, t) for d, t in full if d["n"] >= 40]
    tt = [t for _, t in full if t["n"] >= 100]
    E(
        "semua",
        n=len(full),
        memenuhi_dev=len(ok),
        dev_positif=sum(d["exp"] > 0 for d, _ in ok),
        test_positif=sum(t["exp"] > 0 for t in tt),
        test_n100=len(tt),
        korelasi=float(
            np.corrcoef([d["exp"] for d, _ in ok], [t.get("exp", 0) for _, t in ok])[
                0, 1
            ]
        )
        if len(ok) > 2
        else None,
    )
    best = {}
    for c in cand:
        best.setdefault(c[1], c)
    for bi, (sh, _, nm, th, d, s) in sorted(best.items()):
        E(
            "per_target",
            bar=BAR[bi][0],
            model=nm,
            th=th,
            dev=d,
            test=stats(trades(D, keep[bi][0], s, TEST, AJ), TEST, True),
        )

    def deep(tag, c):
        _, bi, nm, th, d, s = c
        O, T, G, Y, Z, TP = keep[bi]
        p = Z[nm]
        m = ~np.isnan(G) & ~np.isnan(p) & (T >= TEST[0]) & (T < TEST[1])
        e, tab = calib(p[m], Y[m])
        R = trades(D, O, s, TEST, AJ)
        vm = np.median(
            np.concatenate(
                [D[a]["at"][(D[a]["t"] >= DEV[0]) & (D[a]["t"] < DEV[1])] for a in A]
            )
        )
        E(
            "dalam",
            tag=tag,
            bar=BAR[bi][0],
            model=nm,
            th=th,
            ece=e,
            kalibrasi=tab,
            biaya={
                k: stats(trades(D, O, s, TEST, v), TEST, True) for k, v in COST.items()
            },
            tahun={
                str(y): stats(
                    R[(R[:, 0] >= ms(f"{y}-01-01")) & (R[:, 0] < ms(f"{y + 1}-01-01"))],
                    TEST,
                )
                for y in (2024, 2025, 2026)
            },
            rezim={
                n: stats(R[f], TEST)
                for n, f in (
                    ("BTC naik", R[:, 4] == 1),
                    ("BTC datar", R[:, 4] == 0),
                    ("BTC turun", R[:, 4] == -1),
                    ("vol tinggi", R[:, 5] > vm),
                    ("vol rendah", R[:, 5] <= vm),
                )
            },
            waktu_dagang=float(
                np.mean(np.concatenate([s[a][(D[a]["t"] >= TEST[0])] for a in A]))
            ),
        )
        cr = lambda x, l: np.nan_to_num(
            (x > l) & ~(lag(x, 1) > (lag(l, 1) if isinstance(l, np.ndarray) else l))
        ).astype(bool)
        for n, f in (
            ("masuk terus", lambda d: np.ones(len(d["c"]), bool)),
            ("beli saat turun", lambda d: cr(d["rsi"], 35.0) & (d["c"] > d["e1200"])),
            (
                "breakout",
                lambda d: cr(d["c"], d["hi"]) & (d["vr"] > 1.5) & (d["c"] > d["e200"]),
            ),
        ):
            u = {a: f(D[a]) for a in A}
            E(
                "filter",
                tag=tag,
                setup=n,
                tanpa=stats(trades(D, O, u, TEST, AJ), TEST),
                dengan=stats(trades(D, O, {a: u[a] & s[a] for a in A}, TEST, AJ), TEST),
            )

    deep("pemenang", cand[0])
    deep("5/3", best[3])
    O = keep[3][0]
    for n, f in (
        ("BTC naik", lambda d: d["trend"] == 1),
        ("BTC datar", lambda d: d["trend"] == 0),
        ("BTC turun", lambda d: d["trend"] == -1),
    ):
        for bi in range(len(BAR)):
            g = np.concatenate(
                [keep[bi][0][a][0][f(D[a]) & (D[a]["t"] >= DEV[0])] for a in A]
            )
            E(
                "rezim_bruto",
                kondisi=n,
                bar=BAR[bi][0],
                rata=float(np.nanmean(g) - 1),
                bersih=float(np.nanmean(g) * AJ - 1),
            )


if __name__ == "__main__":
    if sys.argv[2] == "fit":
        fit(int(sys.argv[3]))
    else:
        report()
