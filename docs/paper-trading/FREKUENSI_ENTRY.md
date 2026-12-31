# Akun 4: cek beli tiap jam atau tiap menit?

Ditulis dan di-commit **sebelum** hasil ada. Aturan penilaian tidak diubah setelahnya. Akun 4 tidak diubah selama pengujian.

## Yang diuji

Akun 4 mengecek jual tiap menit dan beli tiap jam. Pertanyaannya: apakah hasilnya membaik bila beli dicek lebih sering?
Model, ambang (perkiraan hasil setelah biaya > 0), target 5%, stop 3%, batas 96 jam, harga isi, dan biaya dibuat sama.

| Aturan | Keterangan |
|---|---|
| tiap jam | yang dipakai sekarang, pembanding |
| tiap menit | usulan utama |
| tiap 5 menit, tiap 15 menit | antara keduanya |
| tiap menit, bertahan 15 menit | sinyal harus positif 15 menit berturut-turut |

- Data: candle 1 menit Binance, lima aset. Pemilihan 2022–2023; pengujian Januari 2024–November 2026.
- Di antara jam penuh, fitur memakai jendela 60 menit terakhir yang sudah tutup, supaya skalanya sama dengan data latih.
- Model dilatih ulang tiap kuartal, hanya dari transaksi yang selesai sebelum kuartal itu.
- Isi order seperti kode akun: diputuskan di awal menit, terisi di harga buka menit berikutnya.
- Pembanding derau: aturan tiap jam diulang dengan 60 menit mulai yang berbeda. Selisih yang masih di dalam sebaran itu bisa
  jadi hanya kebetulan pemilihan menit.

## Aturan keputusan

Kandidat: aturan selain "tiap jam" dengan Sharpe tertinggi pada 2022–2023 (biaya Ajaib). Kandidat dipasang di akun 4 (tetap
virtual) hanya bila pada 2024–2026, dengan biaya Ajaib, **semua** terpenuhi:

1. expectancy per transaksi lebih tinggi dari aturan tiap jam;
2. batas bawah interval 95% selisih hasil terhadap aturan tiap jam > 0 (bootstrap blok dua minggu);
3. drawdown tidak lebih besar dari aturan tiap jam;
4. hasil total di atas persentil 95 dari 60 variasi aturan tiap jam.

Kriteria live trading tidak berubah dan tidak dinilai di sini.
