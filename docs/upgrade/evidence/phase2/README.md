# Bukti Phase 2 (riset GitHub & library)

Semua skrip memakai path relatif. File besar (zip kline, venv, cache model) disimpan di luar repo,
di folder saudara `../ctp-research-tmp/` (bisa diganti lewat `RESEARCH_DATA_DIR` / `RESEARCH_VENV_DIR`).

| Skrip | Isi | Interpreter | Hasil |
|---|---|---|---|
| `../probe_gemini.py` | Endpoint Gemini mana yang menerima key di `.env`, model yang tersedia, uji JSON terstruktur bahasa Indonesia | Python 3.12 stdlib | dicatat di laporan (key tidak pernah dicetak) |
| `../github_metrics.py` | Stars/forks/issue/PR/push/lisensi (GitHub API) + versi/`requires_python`/wheel (PyPI) | stdlib | `../github_metrics.md`, `../github_metrics.json` |
| `fetch_klines.py` | Unduh kline bulanan Binance dari data.binance.vision + cek SHA-256 | stdlib | `results/datasets.md` |
| `setup_venvs.py` | Satu venv per kandidat: konflik resolver dengan pin proyek, ukuran, jumlah distribusi, waktu import, pip-audit | stdlib (membuat venv) | `results/venvs.md`, `results/venvs.json` |
| `ta_compare.py` | Indikator vs TA-Lib, warm-up, cakupan & frekuensi pola, konteks tren, kecepatan | venv `ta` | `results/ta_compare.md` |
| `talib_source_check.py` | Syarat pola menurut source C TA-Lib, default candle settings | stdlib | `results/talib_source.md` |
| `indicators_np.py` | Implementasi numpy acuan (indikator gaya TA-Lib + pola yang tidak ada di TA-Lib) | dipakai skrip lain | - |
| `gemini_headlines.py` | 30 judul berita publik berlabel diklasifikasi Gemini Flash-Lite dalam satu request | stdlib | `results/gemini_headlines.md` |

Urutan menjalankan ulang (dari root repo, Windows):

```powershell
py -3.12 docs\upgrade\evidence\phase2\fetch_klines.py
py -3.12 docs\upgrade\evidence\phase2\setup_venvs.py
..\ctp-research-tmp\venvs\ta\Scripts\python.exe docs\upgrade\evidence\phase2\ta_compare.py
py -3.12 docs\upgrade\evidence\phase2\talib_source_check.py
```

Hasil uji ulang dari folder scratch yang benar-benar baru: [`results/rerun_check.md`](results/rerun_check.md).
Untuk menulis hasil ke folder lain (agar `results/` tidak tertimpa), set `RESEARCH_RESULTS_DIR`.

Folder `runs/` berisi salinan hasil (dan skrip apa adanya) dari lima sub-agent riset yang berjalan
otomatis pada 2026-12-09 10:30–13:00 WIB di `d:\projectIndividu\ctp-research-tmp\<area>`. Skrip di
sana memakai path absolut folder scratch itu, jadi perlu disesuaikan bila ingin dijalankan ulang.
Lihat `runs/README.md`.
