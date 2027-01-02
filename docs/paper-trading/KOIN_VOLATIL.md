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

## Hasil (1 Januari 2027)

426 koin pernah terpilih, 1,05 juta baris koin-jam. **Tidak ada kombinasi yang untung**, baik pada 2022–2023 maupun 2024–2026.

Kandidat menurut aturan di atas: beli saat turun, 25/10/168 jam (Sharpe 2022–2023 tertinggi, itu pun -1,73).

| Ukuran, 2024–2026 | Kandidat | Syarat | |
|---|---|---|---|
| Transaksi | 1.139 | ≥ 100 | lolos |
| Expectancy (95%) | -1,94% (-2,94..-0,94) | batas bawah > 0 | gagal |
| Profit factor | 0,70 | ≥ 1,2 | gagal |
| Drawdown | 99,6% | ≤ 20% | gagal |
| Sharpe | -2,23 | ≥ 1,0 | gagal |
| Kuartal untung | 23% | ≥ 60% | gagal |
| Expectancy, biaya +0,3% | -2,24% | > 0 | gagal |

Rata-rata per transaksi untuk aturan yang dipakai akun 4 (target 5%, stop 3%, 24 jam), 2024–2026:

| Aturan | Transaksi | Menang | Biaya utama | Biaya seperti BTC | Tanpa biaya |
|---|---|---|---|---|---|
| breakout 48 jam + volume | 3.815 | 33% | -1,65% | -1,05% | -0,23% |
| beli saat turun, tren naik | 2.673 | 33% | -1,63% | -1,04% | -0,21% |

- **Penyebabnya bukan hanya biaya.** Tanpa biaya pun semua 24 kombinasi rugi. Koin yang sedang paling liar cenderung turun:
  median -13% per bulan, dan memegang ke-20 koin dengan penggantian tiap bulan kehilangan 94% pada 2024–2026.
- 41% pilihan koin pada 2022–2023 adalah koin yang kini sudah dihapus dari Binance.
- Model peluang bisa membedakan sedikit (AUC 0,58–0,62), tetapi tidak cukup untuk menutup penurunan dan biaya.

**Keputusan:** tidak layak menurut kriteria, dan tidak boleh dipakai dengan uang sungguhan. Akun 4 tetap berjalan hanya untuk
dilihat, dengan perkiraan rugi.

## Akun 4 memakai koin cepat sejak 1 Januari 2027

Atas permintaan pemilik akun, agar jual beli koin cepat bisa dipantau di Telegram. Dimulai **sebelum** hasil uji di atas ada, jadi
aturannya belum terbukti untung dan tidak dipilih dari hasil uji. Hanya uang virtual; live trading tetap mati.

- Kode: `backend/app/virtual/movers.py`, layanan `crypto-virtual-active`, data `~/.local/state/crypto-intel/fast.sqlite3`.
- Harga, candle, dan order book diambil dari Indodax (publik, tanpa kunci). Transaksi dihitung dengan menelusuri order book, jadi
  spread dan kedalamannya nyata. Biaya: 0,2111% per sisi dan PPh jual 0,21%.
- Sampai 2 Januari 2027, tiap jam dipantau 10 koin dengan rentang harga 24 jam terbesar, volume ≥ Rp1 miliar, spread ≤ 0,8%. Tanpa lima koin besar,
  stablecoin, dan emas.
- Beli bila candle 1 jam terakhir menembus harga tertinggi 48 jam dengan volume > 1,5x biasanya dan di atas EMA 200, atau RSI turun
  melewati 35 saat harga di atas EMA 1200. Lima tempat, masing-masing mulai Rp100.000.
- Jual bila harga beli tertinggi (bid) menyentuh +5% atau -3%, atau sesudah 24 jam. Dicek tiap menit, jadi gerakan di antaranya bisa
  terlewat dan stop bisa terjual di bawah -3%.
- **Sejak 2 Januari 2027**, atas permintaan pemilik akun: semua koin rupiah yang lolos syarat volume dan spread di atas dianalisis
  tiap jam, tanpa batas jumlah dan termasuk lima koin besar. Stablecoin dan emas tetap tidak ikut. Aturan beli dan jual tidak
  berubah. Ini memperluas pantauan dan belum diuji; hasil sebelum dan sesudah tanggal ini jangan digabung saat dinilai.
- **Versi kedua, juga sejak 2 Januari 2027** (menggantikan dua butir di atas soal lima tempat dan lima koin besar), meniru rencana
  akun sungguhan pemilik:
  - Mulai dari Rp100.000, ditambah Rp100.000 tiap awal bulan (WIB). Biaya deposit tidak dihitung.
  - Lima koin besar kembali tidak ikut. Jumlah koin yang dianalisis tetap tanpa batas.
  - Modal menjadi satu saldo, tidak dibagi tetap. Porsi = 2% saldo dibagi kerugian pada stop yang wajar, yaitu yang terbesar antara 3% dan
    rata-rata rentang harga per jam, ditambah biaya dan spread. Biasanya sekitar setengah saldo per koin; koin yang lebih liar atau
    lebih mahal biayanya mendapat porsi lebih kecil. Porsi di bawah Rp20.000 dilewati.
  - Angka 2% adalah pilihan untuk membatasi risiko, bukan hasil uji, dan tidak membuat aturan belinya untung.
  - Data versi pertama (Rp500.000, tiga kali beli-jual, nilai akhir Rp497.381) disimpan di `movers.sqlite3` dan tidak digabung.
- Mesin lama (`active.py`, lima koin besar) dihentikan tanpa pernah bertransaksi; datanya tetap di `active.sqlite3`. Pengamat LLM
  memakai salinan modelnya sendiri, jadi tidak terpengaruh.
