# Uji ulang dari folder bersih

Tanggal: 2026-12-09 sekitar 14:15–14:35 WIB.

Folder scratch `../ctp-research-tmp` (12,8 GB sisa riset) dihapus seluruhnya. Lingkungan riset dibuat ulang
hanya dari skrip di folder ini (`fetch_klines.py` → `setup_venvs.py` → `ta_compare.py` →
`talib_source_check.py`), dengan hasil ditulis ke folder terpisah (`RESEARCH_RESULTS_DIR`), lalu dibandingkan
dengan file di `results/`.

| File | Hasil |
|---|---|
| `datasets.md` | identik (14 baris; checksum, jumlah baris, rentang waktu, unit timestamp) |
| `talib_source.md` | identik (33 baris) |
| `ta_compare.md` §1–§3 | identik (selisih indikator, warm-up, jumlah pola, konteks tren) |
| `ta_compare.md` §4 | waktu berbeda, seperti wajarnya: TA-Lib 6,5 → 4,6 ms; numpy 108,7 → 58,4 ms; ta 569,8 → 550,2 ms; talipp 5,7 → 2,5 ms |
| `venvs.json` (14 venv) | exit pip, jumlah distribusi, versi paket, dan pip-audit identik; ukuran `ta` dan `pandasta` beda 0,1 MB (cache bytecode); waktu import berbeda |

Konflik resolver tetap sama: `ccxt==4.5.96` + `yfinance==1.8.0` gagal dipasang bersama, dan
`python-telegram-bot==22.8` butuh `httpx<0.29`.
