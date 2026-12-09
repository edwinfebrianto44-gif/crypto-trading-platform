# Rancangan Perintah & Pesan Telegram (Phase 4)

Tanggal: 9 Desember 2026 · Status: disetujui pengguna 9 Des 2026 ("setuju semua")

Telegram adalah satu-satunya UI. Dokumen ini mengatur cara bot menerima perintah, memahami bahasa
Indonesia, menjawab, dan bentuk lima template pesan A–E. Angka di contoh adalah ilustrasi format, bukan data.

## 1. Penerimaan pesan

- Service `bot` memanggil `getUpdates` (long polling, `timeout=50`,
  `allowed_updates=["message","callback_query"]`). Offset disimpan di `bot_state` setelah update selesai
  diproses.
- Saat start: `getMe`, memastikan tidak ada webhook (`getWebhookInfo`), mengambil kunci Redis
  `bot:poller_lock`, lalu `setMyCommands` untuk chat private supaya menu perintah muncul di aplikasi.
- HTTP 409 (ada poller lain pada token yang sama): berhenti polling, kirim alert sistem P1, coba lagi tiap
  5 menit. Ini terjadi bila stack lain memakai token produksi.

## 2. Aturan keamanan

| Aturan | Perilaku |
|---|---|
| Hanya `from.id = 248936256` di chat private `chat.id = TELEGRAM_CHAT_ID` | Selain itu: dicatat `rejected`, tidak dibalas, dihitung di laporan E |
| Grup, channel, pesan terusan (forward), pesan yang diedit | Diabaikan |
| Maksimal 30 perintah per menit | Kelebihan diabaikan, satu peringatan per menit |
| Panjang pesan | Maksimal 1.000 karakter diproses |
| Tombol (callback) | Hanya untuk `pending_actions` milik pengguna yang masih aktif; data callback berisi ID acak, bukan isi transaksi |

## 3. Format pesan

- `parse_mode=HTML`, semua nilai dinamis di-escape (sudah ada di template sekarang). Maksimal 4.096
  karakter; pesan panjang dipecah dengan penanda "(1/2)".
- Rupiah: `Rp10.000`, `Rp1.234.567`; koin murah: `Rp0,001234`. Kuantitas sampai 8 desimal: `0,00000667 BTC`.
  Persen: `−2,35%`. Waktu: `09 Des 2026 14:05 WIB`.
- Setiap harga disertai referensi dan umur data (`IDX`, umur 40 dtk). Setiap asumsi diberi label "asumsi".
- Nilai yang tidak diketahui ditulis "belum diketahui" atau "menunggu input", tidak pernah ditebak.
- Template A, B, D ditutup satu baris: "Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."

## 4. Daftar perintah

| Perintah | Fungsi | Mengubah data | Konfirmasi |
|---|---|---|---|
| `/start`, `/help` | Bantuan singkat + contoh | tidak | - |
| `/beli <ASET> <MODAL> [qty=] [harga=] [fee=] [waktu=] [catatan=]` | Catat pembelian | ya | tidak; tombol ↩️ Batalkan 10 menit |
| `/jual <ASET> <JUMLAH\|PERSEN\|semua> [terima=] [harga=] [fee=] [waktu=]` | Catat penjualan (bisa sebagian) | ya | tidak; tombol ↩️ Batalkan 10 menit |
| `/portfolio` | Ringkasan semua posisi | tidak | - |
| `/detail <ASET>` | Posisi, transaksi, risiko, skenario, konteks teknikal, berita | tidak | - |
| `/riwayat [ASET] [jumlah]` | Transaksi terakhir dengan ID | tidak | - |
| `/modal` | Modal terbuka dan total uang masuk/keluar | tidak | - |
| `/profit` | P/L terealisasi dan belum terealisasi, per aset | tidak | - |
| `/watchlist [tambah\|hapus <ASET>]` | Lihat/ubah aset yang dipantau (tidak masuk portofolio) | ya | ya untuk `hapus` |
| `/hapus_transaksi <ID>` | Void transaksi (tetap tersimpan sebagai jejak) | ya | ya |
| `/lengkapi <ID> [qty=] [harga=] [fee=] [terima=]` *(tambahan)* | Isi kolom yang masih kosong | ya | tidak; nilai yang sudah terisi tidak bisa ditimpa |
| `/catat <ASET> <teks>` *(tambahan)* | Simpan catatan atau keputusan ke `portfolio_notes` | ya | tidak |
| `/status` *(tambahan)* | Laporan kesehatan sistem (template E) | tidak | - |

Perintah tambahan diperlukan untuk aturan prompt: `/lengkapi` untuk transaksi yang belum lengkap, `/catat`
untuk tabel `portfolio_notes`, `/status` untuk melihat kesehatan sistem tanpa menunggu laporan harian.

Perintah slash langsung dicatat karena formatnya ketat dan nilai yang dipahami ditampilkan di balasan,
dengan tombol ↩️ Batalkan selama 10 menit. Kalimat bebas selalu butuh konfirmasi (§7).

## 5. Parser bahasa Indonesia

Urutan: perintah slash → pola kalimat deterministik → (opsional, default mati) Gemini → bila tetap tidak
paham, balas contoh perintah. Gemini hanya menerima teks pesan itu, tanpa data portofolio, dan hasilnya
divalidasi dengan aturan yang sama.

### 5.1 Angka rupiah

1. Buang `Rp`, `IDR`, spasi.
2. Akhiran: `rb`/`ribu`/`k` ×1.000; `jt`/`juta` ×1.000.000; `M`/`miliar`/`milyar` ×1.000.000.000.
3. Pemisah: bila ada `.` dan `,` → `.` ribuan, `,` desimal (`1.234.567,89`). Bila hanya `.` dengan pola
   `d.ddd(.ddd)*` → ribuan (`10.000`). Desimal sebelum akhiran boleh `,` atau `.` (`1,5jt`, `1.5jt`).
   Bila hanya `,` dengan pola `d,ddd(,ddd)*` tanpa akhiran → ribuan gaya Inggris (`10,000`).
4. Selain itu, atau hasilnya < Rp1.000 untuk modal → ambigu, bot bertanya:
   "Maksud Anda Rp1,5 atau Rp1.500.000?"

### 5.2 Kuantitas dan persen

- Kuantitas memakai `,` atau `.` sebagai desimal (`0,00012` = `0.00012`). Bila bagian bulatnya bukan 0
  dan ada tepat 3 digit setelah pemisah (`1.234`), bot meminta konfirmasi tafsiran.
- Persen: `50%`, `50 persen`, `setengah` = 50%. `semua`, `seluruh`, `all` = 100%. `sebagian` = bot bertanya
  berapa.

### 5.3 Aset

Simbol huruf/angka 2–10 karakter, atau alias dari `config/asset_aliases.yaml` ("bitcoin" → BTC, "eth",
"ether", "ethereum" → ETH, "ripple" → XRP, ...). Simbol dicek ke `assets` dan daftar market Binance/Indodax.
Simbol tidak dikenal → saran terdekat; bila pengguna tetap mau, transaksi dicatat dengan peringatan "harga
referensi tidak tersedia".

### 5.4 Pola kalimat

| Maksud | Contoh pola (tidak peka huruf besar) |
|---|---|
| Beli | `(saya\|aku)? (membeli\|beli\|buy\|tambah) <ASET> (sebesar\|senilai)? <RUPIAH>`, `beli <RUPIAH> <ASET>`, tambahan `(di\|dengan)? harga <RUPIAH>`, `dapat <QTY> <ASET>` |
| Jual | `(saya\|aku)? (menjual\|jual\|sell\|lepas\|cut loss\|take profit) (sebagian\|setengah\|semua\|<PERSEN>\|<QTY>)? <ASET>`, tambahan `(dapat\|terima) <RUPIAH>` |
| Modal | `berapa (total)? modal (saya)?` |
| Portofolio | `(bagaimana\|gimana) (kondisi)? (portofolio\|porto) (saya)?`, `portofolio` |
| Profit | `(profit\|untung\|rugi\|cuan) (saya)?` |
| Detail | `(detail\|gimana\|bagaimana) <ASET>` |
| Riwayat | `riwayat\|history (transaksi)?` |

### 5.5 Kasus uji wajib

| Input | Hasil |
|---|---|
| `/beli BTC 10000` | beli BTC, modal Rp10.000, qty & harga menunggu input |
| `/beli btc 10rb` | sama dengan di atas |
| `/beli ETH 25.000 qty=0,0005` | beli ETH, modal Rp25.000, qty 0,0005 (lengkap) |
| `/beli SOL 1,5jt harga=2.350.000` | modal Rp1.500.000, harga Rp2.350.000, qty perkiraan dari harga (berlabel) |
| `/jual BTC 50% terima=6.000` | jual 50% posisi BTC, uang diterima Rp6.000 |
| `/jual BTC semua terima=12.500` | jual seluruh posisi BTC |
| `/jual ETH 0,0002 harga=52jt` | jual 0,0002 ETH di Rp52.000.000; uang diterima menunggu input |
| `Saya membeli BTC Rp10.000` | beli BTC Rp10.000 → minta konfirmasi |
| `Saya membeli ETH Rp25.000` | beli ETH Rp25.000 → minta konfirmasi |
| `beli eth 25rb di harga 52jt` | beli ETH Rp25.000 harga Rp52.000.000 → minta konfirmasi |
| `Saya menjual sebagian BTC` | jual BTC → tanya berapa (persen/qty/semua) dan uang diterima |
| `Berapa total modal saya?` | sama dengan `/modal` |
| `Bagaimana kondisi portofolio saya?` | sama dengan `/portfolio` |
| `beli bitcoin 1.5` | ambigu → tanya maksud jumlahnya |
| `/jual BTC 0,5` (saldo tercatat 0,0001) | ditolak: melebihi saldo |

Kuantitas perkiraan: bila hanya modal dan harga eksekusi yang diberikan, `qty ≈ modal / harga` dipakai untuk
valuasi dengan label "perkiraan, fee belum diketahui", dan transaksi tetap berstatus belum lengkap sampai
kuantitas asli diisi.

## 6. Balasan perintah

### `/beli BTC 10000` (mengikuti contoh prompt)

```
✅ TRANSAKSI BERHASIL DICATAT
Aset: BTC
Modal: Rp10.000
Status: SIMULASI

CATATAN POSISI
Tanggal: 09 Des 2026 14:05 WIB
ID transaksi: #12

Portfolio Memory:
- BTC: Rp10.000
- Jumlah aset: menunggu input kuantitas atau harga eksekusi
- Harga rata-rata: belum lengkap

Catatan berhasil disimpan.
Balas dengan jumlah BTC yang diterima (lihat rincian order di Ajaib), contoh: 0,00000667
[↩️ Batalkan]  [Lewati]
```

Baris `Status:` menunggu keputusan §11. Baris "Portfolio Memory" menampilkan total posisi aset itu setelah
transaksi ini (bukan hanya transaksi ini). Pesan ini hanya terkirim setelah data tersimpan.

### `/jual`

```
✅ PENJUALAN BERHASIL DICATAT · #13
Aset: BTC · Dijual: 50% posisi · Uang diterima: Rp6.000
P/L terealisasi transaksi ini: +Rp1.000 (+20,0%)
Sisa posisi: modal Rp5.000 · jumlah 0,000003335 BTC · rata-rata Rp1.499.250.375
Fee/pajak: sudah termasuk dalam uang diterima (rincian belum diketahui)
[↩️ Batalkan]
```

### `/portfolio`

```
💼 PORTOFOLIO UTAMA · 09 Des 2026 14:10 WIB
Modal terbuka: Rp35.000 (BTC Rp10.000 · ETH Rp25.000)
Nilai (IDX): Rp10.240 untuk BTC · ETH belum bisa dinilai (kuantitas belum diisi)
P/L belum terealisasi (aset yang lengkap): +Rp240 (+2,4%) · P/L terealisasi: +Rp1.000
Jika BTC dijual sekarang (perkiraan, setelah fee 0,30% + pajak 0,21% + slippage 0,10% asumsi): +Rp177

• BTC · 0,00000667 · modal Rp10.000 · nilai Rp10.240 (+2,4%) · risiko NORMAL
• ETH · menunggu kuantitas · modal Rp25.000 · nilai belum bisa dihitung

Harga: IDX umur 35 dtk · BUSD selisih −0,2% · USDT/IDR 18.414
Data belum lengkap: 1 transaksi (#14). Lengkapi dengan /lengkapi 14 qty=...
```

### `/detail <ASET>`

Bagian berurutan: posisi (qty, modal, rata-rata, nilai per referensi, P/L), 5 transaksi terakhir, level
risiko + ringkasan cek 10 pertanyaan, skenario cut-loss (§8 template B), konteks teknikal (tren 15m/1h/4h,
S/R terdekat, RSI, ATR%), berita terkonfirmasi 24 jam, catatan pengguna terakhir.

### `/riwayat`, `/modal`, `/profit`, `/watchlist`, `/hapus_transaksi`, `/lengkapi`, `/catat`

| Perintah | Isi balasan |
|---|---|
| `/riwayat` | `#ID · tanggal · beli/jual · aset · modal/uang diterima · qty · status` (10 terakhir, `/riwayat BTC 20` untuk filter) |
| `/modal` | modal terbuka per aset, total uang keluar (beli), total uang masuk (jual), selisih kas |
| `/profit` | per aset: terealisasi, belum terealisasi (per referensi), total; tanda bila data belum lengkap |
| `/watchlist` | daftar aset yang dipantau beserta sumbernya (pengguna / dipegang / universe); `tambah`/`hapus` hanya mengubah entri pengguna |
| `/hapus_transaksi 12` | ringkasan transaksi #12 + dampak ke posisi → [✅ Ya, void] [❌ Batal] → "🗑️ Transaksi #12 di-void. Posisi BTC dihitung ulang." |
| `/lengkapi 12 qty=0,00000667` | nilai lama → baru, posisi setelah dihitung ulang |
| `/catat BTC tetap hold sampai support 1,45 M` | "📝 Catatan disimpan untuk BTC" |

## 7. Konfirmasi, pembatalan, percakapan

- Kalimat bebas yang mengubah data → pesan konfirmasi berisi tafsiran lengkap + [✅ Konfirmasi] [❌ Batal].
  Berlaku 10 menit.
- Perintah slash yang mengubah data → langsung dicatat + [↩️ Batalkan] selama 10 menit (void otomatis).
- Pertanyaan lanjutan (kuantitas setelah `/beli`, jumlah setelah "jual sebagian") memakai
  `pending_actions`. Maksimal satu pertanyaan aktif; perintah slash baru membatalkan pertanyaan yang
  tertunda dengan pemberitahuan.
- Tombol yang ditekan dua kali atau setelah kedaluwarsa tidak membuat perubahan kedua.

## 8. Template pesan keluar A–E

Prioritas dan aturan kirim ada di [`AGENT_DESIGN.md` §10](AGENT_DESIGN.md#10-notification-orchestrator).

### A. MARKET OPPORTUNITY REPORT (P2 untuk bukti grade A/B; C/D hanya di laporan harian)

```
📈 MARKET OPPORTUNITY REPORT · SOL 15m
Waktu: 09 Des 2026 14:15 WIB · berlaku sampai 15:15 WIB
Harga: IDX Rp2.351.000 (umur 20 dtk) · BUSD Rp2.346.900 (selisih +0,17%)

Setup: Bullish Engulfing di support (detektor v3)
Bukti (5/7): ✔ dekat support Rp2.330.000 · ✔ tren 1h naik · ✔ volume 1,8× · ✔ RSI 38 naik · ✔ MACD histogram naik
             ✖ EMA200 4h di atas harga · ✖ 1h belum close
Zona pantau: Rp2.335.000–Rp2.352.000
Invalidasi tesis: close 15m di bawah Rp2.318.000
Level acuan: R1 Rp2.395.000 · R2 Rp2.440.000

Biaya pulang-pergi (asumsi): fee 0,30% × 2 + pajak jual 0,21% + slippage 0,10% × 2 ≈ 1,01%
Statistik historis (out-of-sample): n=212 · untung bersih 54% (95%: 47–61%) · rata-rata bersih +0,18%
Kualitas bukti: B (menilai bukti, bukan peluang profit)
⚠️ Jangan kejar bila harga sudah di atas Rp2.380.000.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda.
```

Bila statistik belum lolos aturan klaim, baris statistik diganti "Statistik historis: belum cukup bukti".

### B. PORTFOLIO RISK ALERT (P1 untuk HIGH, P0 untuk CRITICAL; WATCH/ELEVATED masuk digest)

```
🔴 PORTFOLIO RISK ALERT · BTC · HIGH RISK (naik dari ELEVATED)
09 Des 2026 14:20 WIB
Posisi: 0,00000667 BTC · modal Rp10.000 · rata-rata Rp1.499.250.375
Harga: IDX Rp1.452.000.000 (umur 15 dtk) · BUSD selisih −0,1%
P/L belum terealisasi: −Rp315 (−3,2%) · jika dijual sekarang (perkiraan): −Rp374

Cek 10 pertanyaan: 7 ya · 2 tidak · 1 tidak diketahui
✔ candle 1h close · ✔ support Rp1.460.000.000 tembus · ✔ gerak 2,4× ATR · ✔ volume jual 1,7×
✔ 4h melemah · ✔ lebih lemah dari pasar · ✖ pasar risk-off · ✔ likuiditas menipis
? berita: tidak ada berita terverifikasi · ✖ dampak ke total portofolio kecil (28%)

Skenario (harga · P/L setelah biaya keluar):
• Normal: Rp1.430.000.000 (−1,5%) · −Rp520
• Bearish: Rp1.405.000.000 (−3,2%) · −Rp686 ← level evaluasi cut-loss
• Severe: Rp1.340.000.000 (−7,7%) · −Rp1.117
• Recovery: impas di Rp1.508.452.600 (+3,9%)
Asumsi: fee 0,30%, pajak 0,21%, slippage 0,10%. Level bukan jaminan harga eksekusi; harga bisa melompat.

Yang perlu Anda putuskan: batas kerugian untuk posisi ini. Catat keputusan dengan /catat BTC ...
Bukan perintah jual. Sistem tidak memasang order.
```

Bila gerbang data gagal atau ≥ 4 pertanyaan tidak bisa dijawab, pesan berganti menjadi "BELUM CUKUP
BUKTI" yang menjelaskan data apa yang kurang, tanpa peringatan penurunan.

### C. DAILY PORTFOLIO REPORT (07:00 WIB)

```
📊 DAILY PORTFOLIO REPORT · Rabu, 09 Des 2026 07:00 WIB
Modal terbuka Rp35.000 · nilai (IDX) Rp10.240 untuk aset yang lengkap · belum terealisasi +Rp240 (+2,4%)
Terealisasi: +Rp1.000 total · +Rp0 dalam 24 jam
Data: belum lengkap (ETH: 1 transaksi menunggu kuantitas)

Per aset: BTC +2,4% · NORMAL | ETH nilai belum bisa dihitung · WATCH
Pasar 24 jam: BTC −1,1% · USDT/IDR 18.414 (JISDOR 18.380) · Fear & Greed 44 (turun dari 51)
Berita terkonfirmasi: 2 (1 menyangkut ETH)
Setup teknikal belum tervalidasi (info saja): 3
Sinyal ringan 24 jam: anomali volume 4 · lonjakan mention komunitas 1
Paper trading 7 hari: 5 trade · rata-rata bersih −0,2%
```

### D. CRITICAL NEWS ALERT (P0, hanya yang terkonfirmasi)

```
🚨 CRITICAL NEWS ALERT · TERKONFIRMASI
<judul singkat, disusun dari data terstruktur>
Sumber: <publisher resmi> + <publisher kedua> · terbit 06:12 WIB · terlihat sistem 06:14 WIB
Terdampak: USDT, Indodax
Kelas dampak: VERY NEGATIVE · alasan: kategori insolvensi exchange, sumber resmi
Reaksi harga sejak terbit: BTC −2,1% (15 m) · volume 3,4× normal
Posisi Anda yang terkait: BTC (modal Rp10.000), ETH (modal Rp25.000)
Waktu berita dan gerak harga berdekatan; itu belum membuktikan sebab.
<link>
```

### E. SYSTEM HEALTH REPORT (07:05 WIB dan `/status`; terpisah dari pesan analisis)

```
🩺 SYSTEM HEALTH REPORT · 09 Des 2026 07:05 WIB
Service: ingestor ✅ analysis ✅ intel ✅ bot ✅ notifier ✅
Sumber data 24 jam: binance.ws 100% · indodax.rest 99,2% (2 gangguan) · okx 100% · coingecko 98,9%
Host: tidur 0× · restart container 0×
Backup: penting 03:00 ✅ 2,1 MB · penuh (Minggu) ✅ · uji restore 01 Des ✅
LLM kemarin: 112/300 request · 0 error
Notifikasi kemarin: P0 0 · P1 2 · P2 5 · digest 3 · ditahan 14
```

Gangguan sistem (service mati, sumber data mati, backup gagal) memakai varian pendek E dengan kategori
`system`, P1, dan tidak pernah dicampur dengan isi analisis.

## 9. Pesan lain

| Pesan | Kapan | Prioritas |
|---|---|---|
| Digest per jam | ada item P2 tertahan, di luar jam tenang | P2 (dikirim tanpa suara) |
| Pergerakan pasar terkorelasi | detektor lama + pola + volume pada aset yang sama dalam satu jendela digabung menjadi satu pesan | P1 bila aset dipegang, P2 bila tidak |
| Balasan perintah | setiap perintah | jalur `reply`, tanpa anggaran dan tanpa jam tenang |

Anomali volume tidak pernah dikirim sebagai pesan sendiri; hanya muncul di korelasi, digest, atau laporan C.

## 10. Uji

- Golden test untuk setiap template (input data tetap → teks persis), termasuk escape HTML dan batas
  4.096 karakter.
- Test parser dengan seluruh tabel §5.5 + kasus acak format angka.
- E2E dengan bot dev: kirim perintah sungguhan, restart `bot` di tengah alur, cek tidak ada transaksi ganda
  dan balasan terkirim sekali.

## 11. Keputusan yang dibutuhkan

Disetujui 9 Des 2026: dua portofolio (`utama` default, `simulasi` lewat `sim`), dan perintah slash langsung
dicatat dengan tombol Batalkan.

1. **Arti "Status: SIMULASI".** Usulan: dua portofolio. `/beli` mencatat transaksi nyata di Ajaib ke
   portofolio `utama` dengan baris `Status: NYATA (dieksekusi manual di Ajaib)`, dan `/beli ... sim`
   mencatat ke portofolio `simulasi` dengan `Status: SIMULASI`. Alternatif: ikuti contoh persis, semua
   transaksi berlabel SIMULASI (artinya bot tidak mengeksekusi apa pun) dan tanpa portofolio latihan.
2. **Perintah slash langsung dicatat dengan tombol Batalkan** (usulan) atau selalu minta konfirmasi.
