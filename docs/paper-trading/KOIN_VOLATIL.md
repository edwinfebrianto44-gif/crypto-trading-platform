# Koin yang bergerak cepat, bukan lima koin besar?

Ditulis dan di-commit **sebelum** hasil ada. Akun virtual tidak diubah. Tidak memakai kunci bursa.

## Pertanyaan

Apakah jual beli cepat menjadi untung bila koinnya dipilih yang naik turunnya cepat?

## Koin

- Tiap awal bulan dipilih 20 koin dengan volatilitas harian tertinggi dari 30 hari sebelumnya, dari semua pasangan USDT Binance,
  **termasuk yang kemudian dihapus**. Tanpa itu, hasil terlihat lebih bagus karena koin yang mati tidak ikut dihitung.
- Syarat: volume harian median ≥ 5 juta USDT dan sudah 60 hari diperdagangkan. Tanpa lima koin besar, stablecoin, emas, dan
  token leverage. Koin yang perdagangannya berhenti dijual di harga terakhir.

## Aturan jual beli

Target/stop/batas waktu: 5/3/24 jam, 8/4/48 jam, 15/7/72 jam, 25/10/168 jam. Masuk: terus-menerus (kontrol), beli saat turun, beli
saat turun dalam tren naik, breakout 48 jam + volume, dan model peluang (14 fitur akun 4, dilatih ulang tiap kuartal pada koin-koin
ini) dengan perkiraan hasil > 0 atau > 1%. Total 24 kombinasi. Candle 1 jam, masuk di harga buka berikutnya, stop didahulukan.
Lima tempat, masing-masing seperlima saldo.

## Biaya

Taker Indodax 0,2%, biaya bursa 0,011%, PPh jual 0,21%, ditambah spread dan slippage per sisi:

| Skenario | Per sisi | Putaran penuh | Dasar |
|---|---|---|---|
| seperti BTC | 0,1% | 0,8% | batas paling ringan |
| **utama** | 0,4% | 1,4% | median 11 koin liar Indodax bervolume ≥ Rp1 miliar per hari |
| terukur semua | 1,15% | 2,9% | median 30 koin terliar Indodax bervolume ≥ Rp200 juta per hari |

Spread diukur dari satu cuplikan order book publik, 1 Januari 2027, order Rp100.000.

## Aturan keputusan

Kandidat: Sharpe tertinggi 2022–2023 dengan ≥ 40 transaksi, biaya utama. Layak dijadikan akun virtual baru hanya bila pada
2024–2026 **semua** terpenuhi: ≥ 100 transaksi; expectancy > 0 dengan batas bawah 95% > 0; profit factor ≥ 1,2; drawdown ≤ 20%;
Sharpe ≥ 1,0; ≥ 60% kuartal untung; expectancy > 0 dengan biaya +0,3%. Ini kriteria A yang sudah dipakai sebelumnya.

Keterbatasan: harga Binance, bukan Indodax. Drawdown dihitung saat transaksi ditutup. Tidak semua koin itu ada di Indodax.

## Akun 4 memakai koin cepat sejak 1 Januari 2027

Atas permintaan pemilik akun, agar jual beli koin cepat bisa dipantau di Telegram. Dimulai **sebelum** hasil uji di atas ada, jadi
aturannya belum terbukti untung dan tidak dipilih dari hasil uji. Hanya uang virtual; live trading tetap mati.

- Kode: `backend/app/virtual/movers.py`, layanan `crypto-virtual-active`, data `~/.local/state/crypto-intel/movers.sqlite3`.
- Harga, candle, dan order book diambil dari Indodax (publik, tanpa kunci). Transaksi dihitung dengan menelusuri order book, jadi
  spread dan kedalamannya nyata. Biaya: 0,2111% per sisi dan PPh jual 0,21%.
- Tiap jam dipantau 10 koin dengan rentang harga 24 jam terbesar, volume ≥ Rp1 miliar, spread ≤ 0,8%. Tanpa lima koin besar,
  stablecoin, dan emas.
- Beli bila candle 1 jam terakhir menembus harga tertinggi 48 jam dengan volume > 1,5x biasanya dan di atas EMA 200, atau RSI turun
  melewati 35 saat harga di atas EMA 1200. Lima tempat, masing-masing mulai Rp100.000.
- Jual bila harga beli tertinggi (bid) menyentuh +5% atau -3%, atau sesudah 24 jam. Dicek tiap menit, jadi gerakan di antaranya bisa
  terlewat dan stop bisa terjual di bawah -3%.
- Mesin lama (`active.py`, lima koin besar) dihentikan tanpa pernah bertransaksi; datanya tetap di `active.sqlite3`. Pengamat LLM
  memakai salinan modelnya sendiri, jadi tidak terpengaruh.
