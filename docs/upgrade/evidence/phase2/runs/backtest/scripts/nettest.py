import time
import urllib.request

URLS = [
    "https://pypi.org/simple/pip-audit/",
    "https://files.pythonhosted.org/packages/py3/p/pip_audit/",
]
for u in URLS:
    t0 = time.time()
    try:
        with urllib.request.urlopen(u, timeout=20) as r:
            b = r.read()
        print("OK", r.status, len(b), f"{time.time() - t0:.1f}s", u)
    except Exception as e:  # noqa: BLE001
        print("ERR", type(e).__name__, e, f"{time.time() - t0:.1f}s", u)

# Download a real wheel (link from the simple index) to measure throughput.
import re

html = urllib.request.urlopen("https://pypi.org/simple/numpy/", timeout=20).read().decode()
links = re.findall(r'href="([^"]+numpy-2\.5\.5-cp312-cp312-win_amd64\.whl[^"]*)"', html)
print("links", len(links))
if links:
    t0 = time.time()
    try:
        with urllib.request.urlopen(links[0], timeout=60) as r:
            n = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                n += len(chunk)
                if time.time() - t0 > 60:
                    break
        dt = time.time() - t0
        print(f"wheel bytes={n} in {dt:.1f}s -> {n / dt / 1e6:.2f} MB/s")
    except Exception as e:  # noqa: BLE001
        print("ERR wheel", type(e).__name__, e)
