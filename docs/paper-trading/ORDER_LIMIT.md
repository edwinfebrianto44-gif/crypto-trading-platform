# Akun 4: apakah order limit dengan biaya maker Indodax menolong?

Ditulis dan di-commit **sebelum** hasil ada. Akun 4 tidak diubah selama pengujian. Tidak memakai kunci bursa.

## Biaya

| Komponen | Nilai | Sumber |
|---|---|---|
| maker / taker pasar IDR | 0,1% / 0,2% | API publik `indodax.com/api/pairs`, 31 Des 2026 |
| PPh jual | 0,21% | [Indodax, PMK 50/2025](https://blog.indodax.com/pmk-50-2025/) |
| biaya bursa per sisi | 0,0111% | [Coin Edition](https://coinedition.com/id/perbandingan-biaya-trading-indodax-tokocrypto/); bukan pengumuman resmi |
| spread dan slippage order pasar | 0,1% per sisi | asumsi; satu cuplikan order book: setengah spread 0,00–0,16% |

Putaran penuh: pasar 0,83%, limit di kedua sisi 0,43%. Stop-loss selalu order pasar.

## Aturan pengisian order limit

- Order terisi hanya bila harga menembus batasnya ≥ 0,05%. Sekadar tersentuh tidak dihitung, karena antrean tidak diketahui.
- Order beli dipasang di bawah harga buka menit setelah keputusan. Bila tidak terisi, dibatalkan dan menunggu jam berikutnya.
- Candle tempat order terisi masih bisa memicu stop, tetapi tidak bisa memicu target.
- Bila stop dan target tersentuh di candle yang sama, dihitung stop.

## Yang dibandingkan

Pasar semua (pembanding); beli pasar + target limit; beli limit −0,05% selama 60 menit; beli limit −0,3% selama 60 menit;
beli limit −0,05% selama 15 menit lalu order pasar. Empat yang terakhir memakai target limit. Masing-masing dengan dua ambang
masuk: ambang akun 4, dan ambang yang disesuaikan dengan biayanya. Data, model, dan periode sama dengan
[FREKUENSI_ENTRY.md](FREKUENSI_ENTRY.md).

## Aturan keputusan

Kandidat: aturan selain pembanding dengan Sharpe **median dari 60 menit mulai** tertinggi pada 2022–2023, minimal 20 transaksi. Kandidat
layak dipasang secara virtual hanya bila pada 2024–November 2026 **semua** terpenuhi:

1. expectancy bersih > 0, dan batas bawah interval 95% > 0;
2. profit factor ≥ 1,2 dan drawdown ≤ 20%;
3. batas bawah selisih hasil terhadap "pasar semua" (ambang akun 4) > 0;
4. expectancy tetap > 0 dengan biaya +0,3%;
5. untung pada ≥ 45 dari 60 menit mulai.

Catatan: periode 2024–2026 sudah beberapa kali dilihat, jadi lolos pun hanya berarti layak diuji virtual. Harga memakai
Binance; order book Indodax lebih tipis, sehingga pengisian sebenarnya bisa berbeda. Kriteria live trading tidak berubah.

## Hasil (31 Desember 2026)

**Tidak lolos. Tidak dipasang.** Pengujian 2024–November 2026, ambang akun 4, biaya Indodax:

| Order | Transaksi | Hasil | Expectancy | Profit factor | Drawdown | Untung dari 60 menit mulai |
|---|---|---|---|---|---|---|
| pasar semua (pembanding) | 143 | −8,5% | −0,29% | 0,86 | 16,6% | 0 |
| beli pasar, target limit | 142 | −7,7% | −0,26% | 0,88 | 16,0% | 0 |
| beli limit −0,05%, 60 menit | 139 | −4,5% | −0,11% | 0,95 | 14,3% | 5 |
| **beli limit −0,3%, 60 menit (kandidat)** | 121 | −9,2% | −0,38% | 0,82 | 13,1% | 2 |
| beli limit −0,05%, 15 menit, lalu pasar | 143 | −6,0% | −0,17% | 0,92 | 16,2% | 3 |

Kandidat dipilih dari Sharpe median 2022–2023 (0,26; 22 transaksi). Kelima syarat gagal: expectancy −0,38% (interval −1,11% s.d.
+0,34%); profit factor 0,82, walaupun drawdown memenuhi; selisih terhadap pasar −0,3% per tahun (−3,4% s.d. +2,6%); expectancy
−0,68% dengan biaya +0,3%; untung hanya pada 2 dari 60 menit mulai.

- **Order limit memang menghemat, tetapi tidak cukup.** Beli limit −0,05% selama 60 menit lebih baik dari order pasar sekitar 1,5%
  per tahun (0,6% s.d. 2,6%), namun tetap rugi. Aturan ini baru terlihat terbaik setelah hasil uji dibuka, jadi tidak dipilih.
- **Order yang tidak terisi justru yang bagus.** Pada kandidat, 19 order terlewat karena harga langsung naik; bila dibeli di harga
  pasar, rata-rata hasil kotornya +3,4%.
- **Biaya murah bukan alasan untuk lebih sering masuk.** Dengan ambang yang disesuaikan ke biaya lebih rendah, semua aturan lebih
  buruk: −20% s.d. −46% dengan 244–534 transaksi. Peluang di dekat ambang tidak sebaik perkiraan model.

Kesimpulan bersama [FREKUENSI_ENTRY.md](FREKUENSI_ENTRY.md): yang kurang adalah kemampuan prediksi model, bukan kecepatan atau jenis
order. Mencoba variasi lain pada data yang sama hanya menambah peluang menemukan hasil bagus karena kebetulan.
