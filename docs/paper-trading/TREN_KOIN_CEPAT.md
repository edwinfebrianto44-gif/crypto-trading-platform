# Koin cepat: ikut tren beberapa hari, bukan jual beli cepat?

Ditulis dan di-commit **sebelum** hasil ada. Akun virtual tidak diubah selama pengujian. Tidak memakai kunci bursa.

## Pertanyaan

[KOIN_VOLATIL.md](KOIN_VOLATIL.md) menunjukkan semua 24 aturan dengan target kecil dan batas waktu pendek rugi, juga tanpa biaya. Apakah
koin cepat bisa untung bila posisi dipegang selama trennya naik, tanpa target, dengan transaksi lebih jarang?

## Data

- Candle harian semua pasangan USDT Binance, **termasuk yang kemudian dihapus**. Tanpa lima koin besar, stablecoin, emas, dan token leverage.
- Koin ikut bila volume harian median 30 hari ≥ 5 juta USDT dan sudah 60 hari diperdagangkan, dihitung dari yang diketahui hari itu.
- Perdagangan yang berhenti lebih dari dua hari, atau harga buka > 5 kali atau < 1/5 harga tutup sebelumnya, dianggap koin baru
  dengan nama lama. Posisi dijual di harga terakhir sebelum itu.

## Aturan jual beli: 32 kombinasi

- **Masuk:** breakout 20 hari; breakout 55 hari; breakout 20 hari dengan volume > 2 kali rata-rata 20 hari; atau tiap minggu lima koin
  dengan kenaikan 28 hari terbesar.
- **Keluar:** harga tutup di bawah low 10 hari; atau turun 25% dari harga tutup tertinggi sejak dibeli.
- **Filter:** tanpa; atau hanya memegang koin saat BTC di atas rata-rata 100 harinya, selain itu semua dijual.
- **Koin:** semua koin ramai; atau separuhnya yang paling liar (volatilitas 30 hari).

Keputusan di harga tutup harian, isi di harga buka berikutnya. Lima tempat, masing-masing seperlima saldo; bila sinyal lebih banyak,
yang kenaikan 28 harinya terbesar didahulukan.

Biaya sama dengan uji sebelumnya: taker 0,2%, bursa 0,0111%, PPh jual 0,21%, ditambah slippage per sisi 0,4% (utama), 0,1% (seperti
BTC), atau 1,15% (terukur semua).

## Aturan keputusan

Kandidat: Sharpe harian tertinggi pada 2021–2023 dengan ≥ 40 transaksi, biaya utama. Dipasang di akun 4 (tetap virtual) hanya bila pada
2024–2026 **semua** terpenuhi:

1. ≥ 100 transaksi;
2. expectancy > 0 dan batas bawah interval 95% (bootstrap mingguan) > 0;
3. profit factor ≥ 1,2;
4. drawdown harian ≤ 20%;
5. Sharpe ≥ 1,0;
6. ≥ 60% kuartal untung;
7. expectancy > 0 dengan biaya +0,3%;
8. hasil di atas persentil 95 dari 200 akun yang membeli koin acak dengan cara keluar, filter, dan kekerapan sinyal yang sama.

Syarat 1–7 adalah kriteria A yang sudah dipakai. Syarat 8 memastikan hasilnya berasal dari pilihan koin, bukan dari pasar yang naik.

Keterbatasan: harga Binance, bukan Indodax, dan tidak semua koin ada di Indodax. Periode 2024–2026 sudah dilihat pada uji lain, jadi
lolos pun hanya berarti layak diuji virtual. Kriteria live trading tidak berubah.
