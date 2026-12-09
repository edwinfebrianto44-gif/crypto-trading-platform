# Hasil run sub-agent riset (salinan)

Lima sub-agent riset berjalan otomatis pada 2026-12-09 sekitar 10:30–13:00 WIB, masing-masing di
`d:\projectIndividu\ctp-research-tmp\<area>` (di luar repo). Mereka berhenti sebelum sempat menulis
ringkasan karena batas kuota layanan, tetapi skrip dan hasil ukurnya tertinggal di folder scratch.
Folder ini berisi salinan file yang dikutip di `docs/upgrade/GITHUB_RESEARCH_REPORT.md`.

| Folder | Isi utama |
|---|---|
| `market-data/` | Binance via data-api.binance.vision (ccxt dan HTTP langsung), pasangan IDR Binance, sumber kurs USD/IDR, sumber market cap, probe API Ajaib, listing Play Store Ajaib Kripto, kutipan PMK 50/2025 dari JDIH |
| `ta-patterns/` | Perbandingan indikator 9 library vs TA-Lib, validasi silang pola numpy vs TA-Lib, cek wheel TA-Lib di image Docker `python:3.12.16-slim-bookworm` |
| `backtest/` | Event study 12 bulan BTCUSDT 15m, walk-forward, uji acak 400 hipotesis, kecocokan dengan backtesting.py/vectorbt/backtrader, simulasi paper trading |
| `agents-telegram/` | Ukuran image Docker per kandidat, smoke test offline (httpx sendiri, python-telegram-bot, aiogram, LangGraph, pydantic-ai, google-genai, REST Gemini), render grafik |
| `news-community/` | Uji RSS/feed, Bluesky Jetstream 5 menit, VADER, benchmark CPU FinBERT/CryptoBERT/IndoRoBERTa, cek lisensi |

Catatan:

- Skrip memakai path absolut folder scratch; sesuaikan bila ingin menjalankan ulang.
- File > 120 KB tidak disalin. Lima skrip agents-telegram (`inspect_genai.py`, `inspect_genai2.py`,
  `smoke_genai.py`, `smoke_own_httpx.py`, `smoke_pydai.py`) sengaja tidak disalin karena berisi string
  key/token palsu yang bisa memicu pemindai secret; hasil run-nya tetap ada di `agents-telegram/evidence/`.
- Tidak ada key, token, atau isi `.env` di folder ini (dipindai saat penyalinan).
- `MANIFEST.txt` mencatat SHA-256 (12 karakter pertama) dan ukuran setiap file.
- Banyak host diblokir filter jaringan PC dev (Fortinet, terlihat sebagai `CERTIFICATE_VERIFY_FAILED`).
  Hasil "gagal" untuk host itu berarti belum diuji, bukan berarti sumbernya mati.
