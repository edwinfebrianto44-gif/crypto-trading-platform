# Portofolio: mencatat transaksi lewat Telegram

Bot mencatat pembelian dan penjualan yang Anda lakukan sendiri di Ajaib, menghitung posisi per aset, dan
menilainya dengan harga IDR. Ini milestone M2 (ledger) dan M3 (harga dan valuasi) dari
[`IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md). Bot tidak pernah mengeksekusi transaksi.
Rancangan lengkap: [`TELEGRAM_COMMAND_DESIGN.md`](upgrade/TELEGRAM_COMMAND_DESIGN.md) §4–7 dan
[`DATABASE_DESIGN.md`](upgrade/DATABASE_DESIGN.md) §2–5. Risiko posisi (M7), `/detail` lengkap, dan laporan
portofolio harian (M4) ada di [bagian akhir](#risiko-posisi-m7); kodenya di-commit dan di-push 17 Des 2026
(`611a432`) dan belum di-deploy ke laptop.

## Perintah

| Perintah | Contoh | Hasil |
|---|---|---|
| `/beli ASET MODAL [qty=] [harga=] [fee=] [waktu=] [catatan=]` | `/beli BTC 10000` | Pembelian dicatat. Bila jumlah aset belum diisi, bot bertanya |
| `/jual ASET JUMLAH\|PERSEN\|semua [terima=] [harga=] [fee=] [waktu=]` | `/jual BTC 50% terima=6000` | Penjualan dicatat, P/L terealisasi dihitung |
| `/lengkapi ID [qty=] [harga=] [fee=] [terima=]` | `/lengkapi 12 qty=0,00000667` | Mengisi kolom yang masih kosong |
| `/hapus_transaksi ID` | `/hapus_transaksi 12` | Void setelah konfirmasi; transaksi tetap tersimpan sebagai jejak |
| `/riwayat [ASET] [jumlah]` | `/riwayat BTC 20` | Transaksi terakhir dengan ID |
| `/modal` | | Modal terbuka per aset, uang keluar dan masuk |
| `/portfolio` | | Posisi dengan nilai pasar, P/L belum terealisasi, perkiraan "jika dijual sekarang" |
| `/profit` | | P/L terealisasi dan belum terealisasi per aset |
| `/detail ASET` | `/detail BTC` | Posisi, nilai per referensi harga, titik impas, 5 transaksi terakhir, catatan terakhir; lalu risiko, skenario, konteks teknikal, dan berita ([`/detail` lengkap](#detail-lengkap)) |
| `/catat ASET teks` | `/catat BTC tetap hold sampai support 1,45 M` | Catatan atau keputusan disimpan |

Tambahkan `sim` di perintah mana pun untuk portofolio latihan, misalnya `/beli BTC 10000 sim`. Portofolio
`utama` (transaksi nyata) dan `simulasi` tidak pernah tercampur.

- `MODAL` adalah seluruh uang yang keluar dari saldo, fee sudah termasuk. `terima=` adalah seluruh uang yang
  masuk setelah fee dan pajak. Karena itu P/L terealisasi tidak butuh rincian fee.
- `qty=` adalah jumlah aset dari rincian order di Ajaib. `harga=` adalah harga eksekusi per unit.
- `waktu=` (WIB): `14:05`, `09/12_14:05`, `09/12/2026_14:05`, `kemarin@20:00`. Tanggal harus disertai jam, dan
  "hari ini" atau "kemarin" dihitung dari saat pesan Anda dikirim. Tanpa `waktu=`, tanggal
  transaksi adalah jam pesan Anda dikirim, juga bila bot baru membacanya belakangan.
- `catatan=` mengambil sisa baris, jadi taruh di akhir.

## Cara angka dibaca

| Ditulis | Dibaca |
|---|---|
| `10000`, `10.000`, `Rp10.000`, `10rb`, `10k` | Rp10.000 |
| `1,5jt`, `1.5jt` | Rp1.500.000 |
| `1,45 M` | Rp1.450.000.000 |
| `1.234.567,89` | Rp1.234.567,89 |
| `0,00012` atau `0.00012` (jumlah aset) | 0,00012 |
| `50%`, `50 persen`, `setengah` | 50% posisi |
| `semua`, `seluruh`, `all` | seluruh posisi |

Angka yang bisa dibaca dua cara tidak ditebak. Bot bertanya, misalnya `1.5` sebagai modal ("Rp1,5 atau
Rp1.500.000?"), `500` sebagai modal (di bawah Rp1.000), atau `1.234` sebagai jumlah aset.

## Tombol dan pertanyaan

- Perintah slash langsung dicatat. Balasannya punya tombol **↩️ Batalkan** selama 10 menit, yang mem-void
  transaksi itu.
- Kalimat bebas, misalnya "Saya membeli BTC Rp10.000" atau "beli eth 25rb di harga 52jt", tidak pernah langsung
  dicatat. Bot menulis tafsirannya dengan tombol **✅ Konfirmasi** dan **❌ Batal**, berlaku 10 menit.
- `/beli` tanpa `qty=` membuka satu pertanyaan: angka berikutnya yang Anda kirim dianggap jumlah aset, misalnya
  `0,00000667`. Tombol **Lewati** menutup pertanyaan itu. Perintah slash lain juga menutupnya, dengan
  pemberitahuan. Pertanyaan berlaku 1 jam.
- Tombol yang ditekan dua kali, atau setelah kedaluwarsa, tidak mengubah apa pun.

## Perhitungan

Metode rata-rata tertimbang per aset dan per portofolio:

- Beli: jumlah dan modal terbuka bertambah.
- Jual sebagian: modal yang keluar = modal terbuka × bagian yang dijual. P/L terealisasi = uang diterima − modal
  yang keluar.
- Jual persen atau semua tetap memberi P/L yang tepat walaupun jumlah aset tidak pernah diisi, selama modal
  setiap pembelian diketahui.
- Penjualan yang melebihi saldo tercatat, penjualan tanpa posisi, atau penjualan per jumlah saat jumlah posisi
  belum diketahui, ditolak dan tidak disimpan.
- Nilai yang belum diketahui ditulis "belum diketahui" atau "menunggu input". Bila hanya modal dan harga yang
  diisi, jumlah aset diperkirakan dari `modal / harga` dan diberi label "perkiraan"; transaksi tetap belum
  lengkap sampai jumlah asli diisi.

Posisi di `portfolio_positions` selalu dihitung ulang dari semua transaksi aset itu, dalam transaksi database
yang sama dengan setiap perubahan. Transaksi bertanggal mundur cukup diurutkan ulang.

## Nilai pasar (M3)

`/portfolio`, `/profit`, dan `/detail` menilai posisi terbuka dengan dua referensi harga IDR:

| Referensi | Sumber | Umur biasa |
|---|---|---|
| `IDX` | Indodax `<ASET>IDR`, close candle 1m terbaru (ingestor mengambilnya tiap menit) | 1–2 menit |
| `BUSD` | Binance `<ASET>USDT` (mid order book terbaru, atau close 1m) × kurs USDT/IDR | beberapa detik |

- Kurs USDT/IDR diambil dari Binance `USDTIDR` (book ticker, tanpa API key) saat ada perintah yang
  membutuhkannya, paling sering sekali per menit, lalu disimpan di `fx_rates`. Bila Binance tidak bisa
  dihubungi, kurs tersimpan yang berumur kurang dari 6 jam dipakai dengan umurnya; bila tidak ada, `BUSD`
  tidak tersedia.
- Referensi utama: `IDX` bila umurnya paling lama 180 detik, lalu `BUSD` bila segar. Bila keduanya basi, yang
  terbaru tetap dipakai dan ditulis "basi, umur …". Aset tanpa harga ditulis "harga tidak tersedia".
- Nilai = jumlah × harga referensi utama. P/L belum terealisasi = nilai − modal terbuka. Posisi yang jumlahnya
  belum diisi tidak dinilai ("nilai belum bisa dihitung").
- "Jika dijual sekarang" memakai asumsi biaya Ajaib, selalu diberi label asumsi: nilai × (1 − slippage 0,10%)
  × (1 − fee 0,30% − PPh 0,21%) − modal. Titik impas = modal / (jumlah × faktor yang sama).
- Selisih `IDX` vs `BUSD` ditampilkan dalam persen bila keduanya ada.
- Setiap harga yang dipakai disimpan di `portfolio_price_history` (dengan waktu di sumber dan umurnya), dan
  setiap perintah menyimpan satu `portfolio_snapshots`. Laporan bisa dihitung ulang dari data itu.

Di PC dev, koneksi TLS ke Indodax dicegat firewall jaringan, jadi hanya `BUSD` yang tersedia. Di laptop
produksi ingestor sudah mengambil candle Indodax, jadi keduanya tersedia.

Di `/detail`, baris perkiraan keluar sekarang bernama "P/L setelah biaya keluar (perkiraan, asumsi biaya Ajaib)",
sama dengan istilah di peringatan risiko. `/portfolio` masih menulis "Jika dijual sekarang".

## Keamanan data

- Ledger hanya bertambah. Koreksi = void (`/hapus_transaksi` atau tombol Batalkan), lalu catat ulang.
  `/lengkapi` hanya boleh mengisi kolom kosong, dan setiap pengisian disimpan di `portfolio_notes` (jenis
  `revision`) dengan nilai lama dan baru.
- Pesan yang sama tidak pernah tercatat dua kali. Kunci transaksi adalah `tg:<chat>:<nomor pesan>` (atau
  `pa:<ID tombol>` untuk kalimat yang dikonfirmasi). Perubahan dan balasannya disimpan dalam satu transaksi
  database; bila bot mati di tengah jalan, update yang datang lagi mendapat balasan yang sama tanpa mengulang
  perubahan.
- Data tombol hanya berisi ID acak, bukan isi transaksi.
- Semua tabel portofolio adalah tabel biasa (bukan hypertable, tanpa retensi) dan masuk backup harian.
  **Sebelum transaksi pertama**, ambil backup penuh: `bash infrastructure/scripts/backup-now.sh full`. Deploy
  lewat `deploy.sh` juga membuat dump penuh sebelum mengganti versi.

## Tabel (migrasi `0010` dan `0011`)

| Tabel | Isi |
|---|---|
| `portfolios` | `utama` (nyata) dan `simulasi`, dibuat oleh migrasi |
| `portfolio_transactions` | Satu baris per beli/jual: modal atau uang diterima, jumlah, harga, fee, waktu, status (`complete` / `incomplete` / `voided`), sumber (`command` / `pattern`), kunci idempotensi |
| `portfolio_positions` | Posisi per aset, dihitung ulang dari ledger |
| `portfolio_notes` | Catatan `/catat` dan riwayat `/lengkapi` |
| `pending_actions` | Tombol dan pertanyaan yang menunggu jawaban, dengan masa berlaku |
| `fx_rates` (migrasi `0011`) | Kurs USDT/IDR yang diambil untuk valuasi |
| `portfolio_price_history` (`0011`) | Harga yang dipakai setiap valuasi |
| `portfolio_snapshots` (`0011`) | Ringkasan nilai portofolio setiap kali dinilai, dan satu baris `daily` per hari dari laporan C |
| `portfolio_alerts` (`0017`) | Setiap perubahan level risiko per aset: level dan level sebelumnya, 10 jawaban, skenario, harga referensi, status, presisi 4 jam |

## Selisih dengan rancangan

- Kunci idempotensi memakai nomor pesan (`tg:<chat>:<message_id>`), bukan `update_id`, karena Telegram memulai
  ulang `update_id` setelah seminggu sepi ([`BOT.md`](BOT.md)).
- Alias aset parser ada di kode (`app/portfolio/parser.py`). `config/asset_aliases.yaml` sekarang ada untuk berita
  (S6), tetapi parser portofolio belum memakainya. Simbol yang tidak dikenal tetap dicatat dengan peringatan "harga
  referensi tidak tersedia".
- "Saya menjual sebagian BTC" dijawab dengan contoh perintah lengkap, tanpa percakapan bertahap.
- Pembacaan kalimat bebas dengan Gemini sudah dibuat (M11) tetapi mati (`BOT_NL_LLM_FALLBACK=false`). Bila
  dinyalakan, transaksi hasil bacaan itu tetap harus dikonfirmasi lewat tombol.
- Valuasi (M3) belum memakai pasangan IDR Binance (`BIDR`), Indodax `ticker_all`, maupun JISDOR. `fx_rates`
  adalah tabel biasa, bukan hypertable. Snapshot dibuat saat ada perintah dan oleh laporan C harian; snapshot per
  jam belum ada.
- Fee tersirat (`modal − kuantitas × harga`, [`DATABASE_DESIGN.md` §4](upgrade/DATABASE_DESIGN.md#4-aturan-akuntansi))
  belum ditampilkan.

## Risiko posisi (M7)

Agen risiko menilai setiap posisi terbuka portofolio `utama`. Rancangan:
[`AGENT_DESIGN.md` §7](upgrade/AGENT_DESIGN.md#7-risk-agent). Runner-nya (loop `risk_runner` di service `analysis`)
mati selama uji paper trading (`RISK_ENABLED=false`). `/detail` tetap menghitung risiko saat diminta.

Prinsip NO PANIC SELL: tidak ada pesan yang menyuruh menjual. Setiap pesan risiko diakhiri "Bukan perintah jual.
Sistem tidak memasang order."

### Gerbang data

Sebelum pertanyaan apa pun, data diperiksa. Bila gagal, levelnya `INSUFFICIENT` ("BELUM CUKUP BUKTI") dengan daftar
data yang kurang:

- harga referensi utama (`IDX`, lalu `BUSD`) lebih tua dari 180 detik (`RISK_PRICE_MAX_AGE_S`);
- `IDX` dan `BUSD` berbeda lebih dari 1,5% saat keduanya segar (`RISK_REF_MAX_DIFF_PCT`);
- kurang dari 150 candle 1h atau 15 candle 4h, atau aset tidak punya pasar Binance USDT.

Indikator dan level dihitung dari candle Binance USDT, lalu dikonversi ke rupiah dengan `k = harga IDR / close
USDT` pada menit yang sama. Faktor itu disimpan bersama hasilnya.

### 10 pertanyaan (`risk_rules v1`)

ATR = ATR14(1h) kecuali disebut lain. Jawaban: ya, tidak, atau tidak diketahui.

| # | Pertanyaan | "Ya" bila | "Tidak diketahui" bila |
|---|---|---|---|
| 1 | Candle 1h tutup turun | close 1h terakhir < close sebelumnya − 0,5 × ATR | kurang dari 2 candle 1h |
| 2 | Support tembus | close 1h < support terdekat (≥ 2 sentuhan) − 0,25 × ATR | tidak ada support terverifikasi |
| 3 | Di luar noise | turun ≥ 2 × ATR dalam 4 jam, atau z EWMA 1h ≤ −3 | kurang dari 200 return 1h |
| 4 | Tekanan jual | volume 1h ≥ 1,5 × median 20 candle dan porsi taker jual ≥ 55% | data taker kosong |
| 5 | Timeframe 4h melemah | close 4h < EMA50(4h), atau EMA20(4h) < EMA50(4h) dan EMA20 turun | kurang dari 150 candle 4h |
| 6 | Lebih lemah dari pasar | return 24 jam aset − return 24 jam BTC ≤ −2 pp (untuk BTC: dibanding median aset yang dipantau) | data 24 jam kurang |
| 7 | Pasar risk-off | BTC 24 jam ≤ −3%, atau ≥ 70% aset yang dipantau turun > 2%, atau Fear & Greed ≤ 25 dan lebih rendah dari hari sebelumnya | ketiga input tidak ada |
| 8 | Berita buruk terverifikasi | berita relevan `official` atau `confirmed`, dampak NEGATIVE atau VERY_NEGATIVE, tentang aset itu atau Ajaib/Indodax, dalam 24 jam | service berita tidak berjalan |
| 9 | Likuiditas memburuk | median spread 1 jam ≥ 2 × median 7 hari, atau depth 1% ≤ 50% median 7 hari | tidak ada snapshot order book |
| 10 | Dampak ke posisi | rugi belum terealisasi ≥ 5% modal posisi; atau posisi ≥ 30% modal portofolio dengan rugi ≥ 3%; atau harga ≤ Bearish + 1 × ATR | jumlah aset belum diketahui |

### Level

| Jawaban "ya" | Level |
|---|---|
| 0–2 | NORMAL |
| 3–4 | WATCH 🟡 |
| 5–6 | ELEVATED 🟠 |
| 7–8 | HIGH 🔴 |
| 9–10 | CRITICAL 🚨 |
| ≥ 4 jawaban "tidak diketahui" | INSUFFICIENT ⚪ (BELUM CUKUP BUKTI) |

- Close 1h di bawah level Bearish menaikkan level minimal ke HIGH. Close di bawah Severe, atau berita VERY_NEGATIVE
  terkonfirmasi tentang Ajaib, Indodax, atau USDT, menaikkan level ke CRITICAL.
- Histeresis: level naik langsung, tetapi turun satu tingkat hanya setelah dua evaluasi penuh berturut-turut di bawah
  ambang level saat ini.
- Evaluasi penuh berjalan saat ada candle 1h baru atau posisi berubah. Di antaranya, evaluasi ringan tiap 60 detik
  (`RISK_INTERVAL_S`) bisa menaikkan level, tetapi tidak menurunkannya.

### Skenario cut-loss (`scenario_rules v1`)

P = harga referensi utama (IDR), S1 dan S2 = support dengan ≥ 2 sentuhan, R1 = resistance terdekat.

| Skenario | Harga |
|---|---|
| Normal | max(S1, P − ATR14(4h)) |
| Bearish | S1 − 0,5 × ATR14(1h); ditandai "level evaluasi cut-loss" |
| Severe | min(S2, P × e^(−3σ)), σ = simpangan baku return harian 30 hari; tidak pernah di atas Bearish |
| Recovery | titik impas = modal / (jumlah × faktor keluar), dan R1 |

- Tanpa support terverifikasi: Normal = P − ATR14(4h), Bearish = P − 2 × ATR14(4h), dengan label "tanpa support
  terverifikasi".
- Per skenario: harga, persen dari P, P/L setelah biaya keluar, porsi portofolio, dan jarak dalam ATR. Biaya memakai
  asumsi Ajaib (fee 0,30%, pajak 0,21%, slippage 0,10%).
- Urutan Severe ≤ Bearish ≤ Normal ≤ P selalu berlaku (property test 10.000 input acak).
- Bila jumlah × harga level melebihi 20% depth 1% order book, pesan menulis "slippage bisa jauh lebih besar".
- Kalimat tetap: level bukan jaminan harga eksekusi; harga bisa melompat; sistem tidak memasang order.

### Pesan, pengingat, dan presisi

- Peringatan B (`risk_level_changed`) muncul bila level berubah, Bearish tembus pada close 1h, atau harga berada
  dalam 0,5 × ATR di atas Bearish saat ELEVATED. Prioritas: CRITICAL P0 (berlaku 30 menit), HIGH P1, WATCH dan
  ELEVATED P2 (masuk digest). NORMAL dan INSUFFICIENT hanya disimpan.
- Pengingat (`risk_reminder`, P2, paling banyak sekali per hari WIB): HIGH atau CRITICAL sudah 24 jam
  (`RISK_REMINDER_AFTER_H`) dan belum ada `/catat` untuk aset itu sejak level dimulai.
- Kedua jenis tetap shadow sampai tercantum di `NOTIFY_PUSH_KINDS`, dan tidak dikirim sama sekali selama orchestrator
  mati. Contohnya bisa dilihat dengan `/contoh risiko` setelah orchestrator menyala. Bentuk pesan:
  [`TELEGRAM_COMMAND_DESIGN.md` §8 B](upgrade/TELEGRAM_COMMAND_DESIGN.md#b-portfolio-risk-alert-p1-untuk-high-p0-untuk-critical-watchelevated-masuk-digest).
- Setiap pemicu disimpan sekali di `portfolio_alerts`, juga setelah restart. Empat jam kemudian `outcome_4h` mencatat
  apakah harga turun lagi ≥ 1 × ATR. `risk-precision --days 7` meringkas presisinya.
- `risk-evaluate` mencetak penilaian semua posisi terbuka sekarang tanpa menyimpan apa pun. `risk-replay --days 30`
  memutar ulang evaluasi per jam di atas candle tersimpan dengan posisi sintetis, lalu mencetak jumlah per hari dan
  contoh.

## `/detail` lengkap

Untuk posisi terbuka, `/detail ASET` menambah baris berikut di bawah posisi, nilai, dan transaksi:

```
Risiko: {LEVEL} sejak {waktu} · {y} ya · {n} tidak · {u} tidak diketahui (risk_rules v1)
Skenario: Normal {Rp} · Bearish {Rp} ← cut-loss · Severe {Rp} · impas {Rp}
Teknikal: tren 15m {naik | turun | datar} · 1h {…} · 4h {…} · S1 {Rp} ({x} ATR) · R1 {Rp} · RSI 1h {v} · ATR% 1h {v}
Berita terkonfirmasi 24 jam: {n} · {judul terbaru}
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda.
```

- Bagian ini dihitung saat perintah dikirim (evaluasi ringan) dan tidak menyimpan apa pun.
- Level dan "sejak" mengikuti state terakhir runner risiko. Tanpa runner (`RISK_ENABLED=false`), level dihitung saat
  itu tanpa riwayat histeresis.
- Bila data kurang: "Risiko: BELUM CUKUP BUKTI · dinilai {waktu} · data kurang: …".
- Bila bagian ini gagal dihitung, baris posisi tetap dijawab.

## Laporan portofolio harian (laporan C)

Laporan C (`report_portfolio_daily`) dibuat sekali per hari WIB mulai 07:10 (`NOTIFY_PORTFOLIO_REPORT_TIME_WIB`).
Laporan yang terlewat dikirim belakangan pada hari yang sama. Laporan ini hanya berjalan bila orchestrator menyala,
dan tetap shadow sampai `report_portfolio_daily` tercantum di `NOTIFY_PUSH_KINDS`. Selama uji paper trading
laporan ini tidak dibuat; laporan harian paper trading 07:05 sudah memuat kondisi pasar.

Isi untuk portofolio `utama`:

- modal terbuka, nilai untuk posisi yang punya harga (dengan referensi yang dipakai), P/L belum terealisasi, P/L
  terealisasi total dan 24 jam;
- data yang belum lengkap (misalnya transaksi yang belum punya jumlah aset);
- per aset: P/L belum terealisasi dalam persen dan level risiko. Level diambil dari baris `portfolio_alerts` terbaru
  untuk aset itu di portofolio `utama`, berapa pun umurnya, dan ditulis seperti di peringatan B (misalnya "HIGH RISK"
  atau "BELUM CUKUP BUKTI"). Aset tanpa baris itu tertulis "risiko belum dinilai", misalnya selama runner risiko
  belum pernah menyala (`RISK_ENABLED=false`);
- pasar 24 jam: BTC, USDT/IDR (JISDOR: belum tersedia), Fear & Greed dan nilai 7 hari sebelumnya;
- jumlah berita terkonfirmasi dan berapa yang menyangkut aset Anda;
- sinyal ringan 24 jam: anomali volume dan lonjakan mention komunitas;
- paper trading 7 hari untuk peluang A/B, hanya bila ada transaksinya.

Setiap laporan menyimpan satu `portfolio_snapshots` berjenis `daily`. Kurs USDT/IDR diambil dari candle `USDTIDR`
yang tersimpan, jadi notifier tidak butuh akses jaringan tambahan.
