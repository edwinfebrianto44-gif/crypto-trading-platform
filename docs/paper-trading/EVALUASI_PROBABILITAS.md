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

## Hasil kriteria A (31 Desember 2026)

**Tidak lolos. Live trading tetap mati.** Kriteria di atas tidak diubah setelah hasil keluar.

Pemenang menurut aturan pemilihan: MLP dengan kalibrasi isotonic, target 1,5 dan stop 0,9 kali volatilitas harian,
batas 96 jam, ambang perkiraan hasil > 0,5%. Pada 2022–2023 hasilnya +22,2% (45 transaksi, Sharpe 1,07). Pada 2024–2026:

| No | Kriteria | Hasil | Status |
|---|---|---|---|
| 1 | ≥ 100 transaksi | 351 | lolos |
| 2 | expectancy > 0, batas bawah > 0 | −0,16% per transaksi, interval −1,01% s.d. +0,66% | gagal |
| 3 | profit factor ≥ 1,2 | 0,95 | gagal |
| 4 | drawdown ≤ 20% | 27% | gagal |
| 5 | Sharpe ≥ 1,0 | −0,37 | gagal |
| 6 | ≥ 60% kuartal untung | 54% | gagal |
| 7 | ECE ≤ 3 poin, Brier lebih baik dari dasar | ECE 2,3; Brier +0,42% terhadap dasar | lolos |
| 8 | expectancy > 0 pada uji tekan | −0,46% | gagal |

Hasil total −21,9% (Ajaib), −11,8% (Indodax), dan +55,8% bila biaya nol: biaya menghabiskan keunggulan yang ada.

### Temuan

- **Pemilihan tidak bertahan.** Dari 504 kombinasi, korelasi Sharpe 2022–2023 dengan 2024–2026 hanya 0,08. Dua dari 12
  kandidat teratas positif di periode uji (+4,0% dan +5,4%), intervalnya melewati nol. Memilihnya sekarang berarti memilih
  setelah melihat hasil.
- **Model rumit tidak lebih baik.** Pada target 5/3 dengan Platt, AUC uji: logistik harga 0,571; logistik lengkap 0,575;
  LightGBM harga 0,564; LightGBM lengkap 0,542; ExtraTrees 0,562; MLP 0,561; gabungan 0,568.
- **Menambah fitur bisa merusak.** Fitur tambahan menaikkan AUC logistik 0,004 tetapi menurunkan LightGBM 0,022.
- **Target 5/3 bukan pilihan unggul.** Konfigurasi 5/3 terbaik: 161 transaksi, −20,9%, PF 0,67. Tanpa biaya pun hanya +5,7%.
- **Filter peluang mengurangi rugi, belum menghasilkan untung.** Beli saat turun (target volatilitas): −67,4% menjadi
  −9,9%. Breakout: −81,4% menjadi −17,0%. Masuk terus: −99,5% menjadi −21,9%.
- **Kapan tidak masuk.** Rata-rata bruto semua entry negatif saat BTC turun, pada kedelapan target, dan negatif saat BTC
  datar pada tujuh target. Saat BTC naik positif, tetapi di bawah biaya pada semua target. Pada transaksi pemenang, BTC
  datar (35 transaksi) −15,0% dan volatilitas rendah (22 transaksi) −6,9%; sampelnya kecil.

## Uji awal label berita LLM (31 Desember 2026)

Tidak didaftarkan sebelumnya, jadi bersifat eksplorasi. Data: 780 berita yang dilabeli Gemini secara langsung, 290 di
antaranya positif atau negatif, selama sekitar dua minggu. Masuk dihitung setelah label selesai. Arah harga rata-rata
periode itu dikurangkan. Interval 95% dari bootstrap harian (13 hari).

| Jarak | BTC | Rata-rata 5 aset |
|---|---|---|
| 1 jam | −0,01% (−0,06% s.d. +0,04%) | 0,00% (−0,05% s.d. +0,04%) |
| 4 jam | −0,05% (−0,20% s.d. +0,19%) | −0,01% (−0,17% s.d. +0,23%) |
| 24 jam | +0,34% (−0,10% s.d. +0,96%) | +0,35% (−0,02% s.d. +0,88%) |

Belum ada bukti bahwa label itu berguna untuk masuk pasar, dan nilai 24 jam pun di bawah biaya 0,8–1,0%. Dua minggu terlalu
singkat untuk menyimpulkan bahwa label itu tidak berguna. Koreksi: versi pertama dokumen ini menulis bahwa LLM hanya
3 kali mengenali lima aset. Itu keliru, karena `llm_assets` hanya berisi tambahan di luar kamus. Pengujian lanjutannya:
[PENGAMAT_LLM.md](PENGAMAT_LLM.md).

Pengujian LLM pada berita lama tidak dipakai sebagai bukti: model mungkin sudah tahu kejadian sesudahnya dari data latihnya.

## Mengulang

`infrastructure/research/fetch_data.py` mengambil data, `evaluate.py . fit 0..7` melatih, `evaluate.py . report` membuat
laporan, dan `news_llm_test.py news.jsonl` menguji label berita. Perlu numpy, scikit-learn, dan lightgbm di venv terpisah.
