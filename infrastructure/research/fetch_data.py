import json, os, time, urllib.request, concurrent.futures as cf, numpy as np

HR = 3600000
S = int(np.datetime64("2020-12-01", "ms").astype("int64"))


def page(a, t):
    u = f"https://data-api.binance.vision/api/v3/klines?symbol={a}USDT&interval=1h&startTime={t}&limit=1000"
    for k in range(6):
        try:
            return [
                [float(b[i]) for i in (0, 1, 2, 3, 4, 5, 8, 9)]
                for b in json.load(urllib.request.urlopen(u, timeout=20))
                if b[6] < time.time() * 1000
            ]
        except Exception:
            if k == 5:
                raise
            time.sleep(3)


with cf.ThreadPoolExecutor(5) as ex:
    for a in ["BTC", "ETH", "BNB", "XRP", "SOL"]:
        r = [
            z
            for g in ex.map(
                lambda t: page(a, t), range(S, int(time.time() * 1000), 1000 * HR)
            )
            for z in g
        ]
        x = np.array(r)
        x = x[np.unique(x[:, 0], return_index=True)[1]]
        np.save(f"full-{a}.npy", x)
        print(a, x.shape, int((np.diff(x[:, 0]) != HR).sum()), "gaps", flush=True)
d = json.load(
    urllib.request.urlopen("https://api.alternative.me/fng/?limit=0", timeout=30)
)["data"]
np.save(
    "fng.npy",
    np.array(sorted([int(z["timestamp"]) * 1000, int(z["value"])] for z in d), float),
)
print("fng", len(d))
