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

## Hasil (31 Desember 2026)

**Tidak dipasang. Akun 4 tetap mengecek beli tiap jam.**

Pengujian Januari 2024–November 2026, biaya Ajaib:

| Aturan | Transaksi | Hasil | Expectancy | Profit factor | Drawdown | Tanpa biaya |
|---|---|---|---|---|---|---|
| **tiap jam (dipakai)** | 143 | −12,0% | −0,47% | 0,79 | 17,9% | +15,2% |
| tiap 15 menit | 192 | −26,1% | −1,00% | 0,60 | 26,5% | −2,2% |
| tiap 5 menit | 212 | −20,3% | −0,65% | 0,72 | 20,5% | +14,5% |
| tiap menit | 235 | −17,8% | −0,41% | 0,82 | 19,6% | +38,1% |
| tiap menit, bertahan 15 menit | 173 | −16,0% | −0,61% | 0,73 | 16,6% | +12,3% |

Kandidat menurut aturan pemilihan adalah **tiap 5 menit** (Sharpe 2022–2023 −0,63, tertinggi di antara yang lebih sering).
Keempat syarat gagal:

1. expectancy −0,65%, lebih rendah dari −0,47%;
2. selisih log tahunan −3,4%, interval −8,0% s.d. +0,2%: batas bawah tidak di atas nol;
3. drawdown 20,5%, lebih besar dari 17,9%;
4. hasil −20,3%, di bawah persentil 95 variasi tiap jam (−7,9%), bahkan di bawah yang terburuk (−19,4%).

Aturan tiap menit juga tidak memenuhi syarat 2, 3, dan 4. Pada 2022–2023 semua aturan yang lebih sering rugi 5–7%, sedangkan
tiap jam untung 3,1% (28 transaksi).

- **Biaya memakan tambahan transaksinya.** Tanpa biaya, tiap menit unggul (+38% dibanding +15%), tetapi transaksinya 64%
  lebih banyak. Setelah biaya hasilnya lebih buruk.
- **Menit pengecekan sendiri sudah memberi derau besar.** Aturan tiap jam yang sama, dimulai pada menit berbeda, menghasilkan
  −19% s.d. −7%. Tidak satu pun dari 60 variasi itu untung.
- Pemeriksaan: aturan tiap jam di sini memberi 143 transaksi dan −12%, sesuai backtest candle 1 jam (143 transaksi, −13%).

Akun 4 tetap merugi pada semua aturan, jadi tetap hanya alat ukur virtual.
