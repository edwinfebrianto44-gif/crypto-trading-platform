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
