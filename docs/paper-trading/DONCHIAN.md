# Akun virtual kedua: Donchian 20/10

Uang virtual Rp500.000 (Rp100.000 per aset: BTC, ETH, BNB, XRP, SOL), dimulai dari kas pada 31 Des 2026. Akun ini
terpisah dari uji `ptv-20261214`: proses, database, dan kodenya sendiri. Hasilnya tidak masuk laporan uji itu.

- **Beli** bila close harian di atas high tertinggi 20 hari sebelumnya. **Jual** bila close harian di bawah low
  terendah 10 hari sebelumnya. Keputusan sekali sehari setelah candle harian tutup (07:00 WIB).
- Fill memakai open candle 1 menit pertama setelah keputusan, dengan biaya `ajaib_assumed_v1`.
- Bila mesin mati lebih dari sehari, hanya hari terakhir yang diputuskan; hari yang terlewat tidak diulang.

## Kenapa aturan ini

Sembilan aturan ditetapkan sebelum hasilnya dilihat. Donchian 20/10 punya Sharpe tertinggi pada 2020–2023, lalu diuji
pada 2024–2026: +30% (drawdown 44%), dibanding `risk_overlay_v1` +11% (43%) dan tahan +3% (72%). Aturan ini tetap rugi
13% di 2025 dan 13% di 2026. Aset dipilih dari koin yang bertahan sampai sekarang, jadi hasil historisnya cenderung
terlalu bagus. Ini bukan bukti keuntungan.

## Menjalankan

    cd ~/Documents/crypto-trading-platform/backend
    .venv/bin/python -m app.virtual.donchian status

Timer systemd pengguna `crypto-virtual-donchian.timer` menjalankan `tick` tiap jam (aman diulang). Log:
`journalctl --user -u crypto-virtual-donchian`. Mematikan: `systemctl --user disable --now crypto-virtual-donchian.timer`.
Data: `~/.local/state/crypto-intel/donchian.sqlite3` (belum masuk backup).

## Akun realtime

Akun ketiga dengan modal, aset, dan batas yang sama, tetapi harga diperiksa tiap menit: beli begitu harga di atas high
20 hari, jual begitu di bawah low 10 hari. Service `crypto-virtual-realtime.service`; status:
`.venv/bin/python -m app.virtual.donchian status --realtime`.

Backtest 2024–2026 dengan candle 1 jam: +90% bila terisi tepat di batas, +69% bila 0,3% lebih buruk, +30% bila 1% lebih
buruk (versi harian +30%). Pada 2025–2026 hasilnya tetap sekitar nol atau rugi. Varian ini diuji setelah hasil periode
uji terlihat, jadi buktinya lebih lemah daripada pemilihan versi harian.

## Pesan Telegram

Dikirim ke chat yang sama oleh `crypto-virtual-notify.service`, terpisah dari notifier stack:

| Akun | Ciri pesan |
|---|---|
| 1 · uji lama | Judul `PAPER TRADING` atau `akun utama`, seperti sebelumnya |
| 2 · harian | Diawali `📅 AKUN 2 · HARIAN` |
| 3 · realtime | Diawali `⚡ AKUN 3 · REALTIME` |

Satu pesan per beli atau jual, dan satu ringkasan akun 2 dan 3 tiap hari pukul 07:10 WIB (`📊 RINGKASAN AKUN VIRTUAL`).
Antara 23:00 dan 06:00 pesan masuk tanpa bunyi.
