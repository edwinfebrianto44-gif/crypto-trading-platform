# Evaluasi model probabilitas

Rencana dan kriteria ditetapkan 31 Des 2026, sebelum evaluasi ini dijalankan. Hasil ditambahkan di bagian bawah tanpa
mengubah kriteria. **Live trading tetap mati sampai semua kriteria A dan B lulus.**

## Rencana

- Data: candle 1 jam Binance BTC, ETH, BNB, XRP, SOL sejak Des 2020, dan Fear & Greed harian (dipakai sehari
  sesudahnya). Entry di open jam berikutnya. Bila target dan stop tersentuh di candle yang sama, dihitung stop.
- Walk-forward: model dilatih ulang tiap 6 bulan hanya dari transaksi yang sudah selesai sebelum tanggal latih.
  20% terakhir data latih, dengan jeda, hanya untuk kalibrasi.
- Pemilihan memakai 2022–2023. Pengujian memakai 2024–2026. Catatan: periode 2024–2026 sudah pernah dilihat untuk
  model logistik dan aturan sederhana, jadi bukti yang benar-benar baru hanya uji forward.
- Model: tingkat dasar, logistik, ExtraTrees, LightGBM, MLP, dan gabungannya; fitur harga saja atau ditambah arus order,
  volatilitas relatif, sentimen, dan waktu. Kalibrasi: tanpa, Platt, isotonic.
- Target/stop/batas waktu: 3/2/48j, 3/3/48j, 3/5/96j, 5/3/96j, 5/5/96j, 8/4/168j, 10/5/240j, dan 1,5/0,9 kali
  volatilitas harian (96j). Ambang perkiraan hasil: > 0, > 0,5%, > 1%.
- Pemenang: Sharpe tertinggi 2022–2023 dengan sedikitnya 40 transaksi.
- Biaya per putaran: Ajaib 1,0% (komisi 0,3% per sisi, PPh jual 0,21%, slippage dan spread 0,1% per sisi), Indodax 0,8%,
  dan uji tekan Ajaib + 0,3%. Swap nol karena spot tanpa pinjaman.

## Kriteria A: backtest pemenang pada 2024–2026, biaya Ajaib

1. sedikitnya 100 transaksi;
2. expectancy bersih > 0, dan batas bawah interval 95% (bootstrap mingguan) > 0;
3. profit factor ≥ 1,2;
4. drawdown maksimum ≤ 20%;
5. Sharpe ≥ 1,0;
6. sedikitnya 60% kuartal yang bertransaksi untung;
7. galat kalibrasi (ECE) ≤ 3 poin persen dan Brier lebih baik dari tingkat dasar;
8. expectancy tetap > 0 pada uji tekan biaya.

## Kriteria B: uji forward virtual

Sedikitnya 60 hari dan 30 transaksi, expectancy > 0, drawdown ≤ 20%, dan ECE ≤ 10 poin persen.
