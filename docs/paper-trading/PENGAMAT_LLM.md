# Pengamat LLM: apakah bacaan berita menambah informasi?

Status: observasi. Tidak memengaruhi akun virtual, uji paper, atau modul order. Live trading tetap mati.

Dokumen ini ditulis dan di-commit **sebelum** hasil pertama ada. Kriteria tidak diubah setelahnya.

## Yang diuji

Apakah model statistik akun 4 menjadi lebih baik bila ditambah hasil bacaan LLM atas berita, pada jam, aset, dan biaya yang
sama? LLM tidak memberi suara BUY/SELL/HOLD. LLM mengubah teks menjadi data, lalu model statistik menilai data itu.

## Pemisahan

- Kode di `backend/app/observer/`. Tidak mengimpor akun virtual, uji paper, koneksi bursa, atau modul order, dan tidak
  diimpor oleh mereka. Dijaga oleh `tests/unit/test_observer.py`.
- Database sendiri di `~/.local/state/crypto-observer/`. Dari `.env` hanya kunci Gemini dan dua nilai Telegram yang diambil.
- Layanan systemd sendiri, dengan batas memori dan prioritas rendah. Kunci bursa dan database akun ditutup dari layanan ini.
- Data observasi tidak bisa diubah atau dihapus (pemicu database).

## Audit data lama (31 Desember 2026)

| Yang diperiksa | Temuan |
|---|---|
| Rentang | berita pertama tersimpan 17 Des 2026 09:51 UTC, bukan awal Desember; 1.305 berita |
| Urutan waktu | tidak ada berita dengan waktu terbit setelah terlihat, tidak ada label LLM sebelum beritanya |
| Jeda | terbit ke terlihat: median 5,8 menit, persentil 90 4,9 jam (tumpukan saat pertama menyala) |
| Terlalu lama | 35 berita berumur lebih dari 24 jam saat terlihat; 9 tanpa waktu terbit. Tidak dibaca |
| Isi | 836 berita (64%) hanya berisi teks templat Crypto Briefing; semuanya keliru ditandai relevan karena kata "Crypto" |
| Label LLM lama | 780 berita; tanpa jenis dampak tidak langsung, tanpa kekuatan dan durasi |
| Pemetaan aset langsung | sudah benar lewat kamus. Kolom `llm_assets` hanya berisi tambahan di luar kamus |
| Reaksi harga lama | 453 berita, hanya sampai 4 jam, tanpa pengurangan arah pasar. Dihitung ulang di sini |

Koreksi: pernyataan sebelumnya bahwa LLM "hanya 3 kali" mengenali lima aset keliru, karena membaca `llm_assets` saja.

## Cara kerja

1. Lima belas umpan resmi, ekonomi, dan kripto dibaca tiap 5 menit. Teks templat dibuang. Berita yang sama dikelompokkan.
2. Gemini `gemini-3.5-flash-lite`, suhu 0, membaca judul dan ringkasan saja. LLM tidak diberi harga, posisi, atau hasil.
   Yang dicatat: relevan atau tidak, jenis peristiwa, kebaruan, arah, kekuatan 0–3, durasi, aset, sumber, waktu terbit, waktu
   terlihat, waktu dibaca, dan alasan singkat.
3. Setiap berita dihubungkan ke aset: langsung, ekosistem, lewat BTC, atau lewat pasar. Asal hubungan ikut dicatat.
4. Fear & Greed, funding, kapitalisasi pasar, dominasi BTC, dan TVL disimpan tiap jam, tanpa LLM.

Keyakinan LLM disimpan sebagai pernyataan LLM. Tidak dipakai model dan tidak pernah diperlakukan sebagai peluang.

Uji pemetaan sebelum mulai, 79 judul nyata yang dilabeli tangan oleh asisten: aset langsung 32 dari 32 benar tanpa salah
tambah; berita makro terhubung ke kelima aset 5 dari 5 (sistem lama 0); berita non-kripto yang ditandai relevan 0 dari 46.
Judul yang ambigu tidak diikutkan, jadi angka di lapangan bisa lebih rendah.

## Mencegah kebocoran

- Bacaan baru berlaku sejak tersimpan, bukan sejak beritanya terbit. Untuk data lama: 10 menit setelah berita terlihat.
- Keputusan di awal jam memakai candle yang sudah tutup; masuk di harga buka berikutnya. Bila target dan stop tersentuh di
  candle yang sama, dihitung stop.
- Model hanya belajar dari jam yang jangka 96 jamnya habis sebelum blok uji dimulai. Jam yang lebih baru tidak dihitung,
  walaupun sebagian hasilnya sudah ada: yang cepat selesai bukan contoh yang adil.
- Model Gemini yang sama sudah menjawab pada 17 Des 2026, jadi data latihnya tidak bisa memuat harga sesudah itu. Ini
  mengandaikan Google tidak mengganti model di balik nama yang sama; versi jawaban dicatat pada setiap panggilan.
- Prompt, fitur, model dasar, dan kode evaluasi dikunci dengan hash. Layanan menolak berjalan bila berubah. Memperbaikinya
  berarti memulai periode baru.

## Data lama dan data baru

- **Data lama (17–31 Desember)** melatih model dan dipakai untuk eksplorasi. Hasilnya tidak bisa meluluskan apa pun.
- **Data baru** adalah data uji sejak jam pertama. Model dilatih ulang tiap blok 4 hari dari semua hasil yang sudah selesai.

## Pembanding

Semua memakai regresi logistik yang sama, dilatih pada jam yang sama. Target: +5% sebelum −3% dalam 96 jam.

| Model | Fitur |
|---|---|
| statistik | skor model akun 4 |
| statistik+LLM | ditambah dampak langsung, dampak tidak langsung, berita terbaru, jumlah berita |
| statistik+non-LLM | ditambah nada kata kunci, jumlah berita, Fear & Greed, funding |
| statistik+non-LLM+LLM | semuanya |

## Kapan putusan diambil

Bukan pada tanggal, melainkan pada jumlah bukti. Satu transaksi bisa berlangsung 96 jam, jadi satu blok independen adalah
4 hari dengan sedikitnya 48 jam data lengkap. Putusan diambil pada **6, 10, 15, 20, dan 30 blok** data baru. Tiap kali dipakai
batas satu sisi 1%, sehingga peluang lulus karena kebetulan paling besar 5% untuk kelimanya. Angka di antara waktu itu hanya
sementara. Blok pertama paling cepat selesai sekitar 28 hari setelah mulai (24 hari ditambah 4 hari menunggu hasil).

## Kriteria kelulusan (semua wajib)

1. Harga bergerak searah bacaan LLM 24 jam sesudahnya, setelah arah pasar dikurangkan; batas bawah > 0; ≥ 100 dampak.
2. Brier membaik ≥ 1% dibanding model tanpa LLM, batas bawah > 0.
3. ECE ≤ 10 poin persen, dan tidak lebih dari 1 poin di atas model tanpa LLM.
4. Brier membaik pada ≥ 3 dari 5 aset.
5. LLM tetap membantu di atas data non-LLM.
6. Uji plasebo: fitur LLM yang waktunya digeser jarang sebaik aslinya (p ≤ 0,05).
7. Expectancy setelah semua biaya > 0 dan tidak kalah dari model tanpa LLM; ≥ 30 transaksi.
8. Expectancy tetap > 0 bila biaya naik 0,3%.
9. Profit factor ≥ 1,2.
10. Drawdown ≤ 20% (dihitung saat transaksi ditutup).

Biaya: Ajaib 1,0% per putaran, Indodax 0,8% sebagai pembanding. Swap nol karena spot.

**Lulus** hanya memberi izin menguji LLM sebagai akun virtual baru. Bukan live trading, dan akun 4 tidak diubah.
**Gagal** bila sampai 30 blok belum lulus, atau sejak 10 blok batas atas perbaikan pun di bawah 1%.
Selain itu **lanjut mengumpulkan data**.

Dampak per aset, jenis berita, dan durasi adalah eksplorasi, karena banyaknya perbandingan membuat sebagian terlihat berarti
secara kebetulan.

## Keterbatasan yang sudah diketahui

- Model statistik jarang menemukan peluang positif, jadi 30 transaksi bisa butuh waktu lama. Bila prediksi membaik tetapi
  transaksi belum cukup, putusannya "belum cukup bukti".
- Server mati berarti jam itu tidak dihitung, untuk semua model.
- Sebagian besar umpan memberi judul dan ringkasan pendek, bukan isi artikel.

## Menjalankan

Dari `backend/`:

- keadaan: `.venv/bin/python -m app.observer.service status`
- evaluasi manual: `.venv/bin/python -m app.observer.evaluate`
- mencatat perubahan pada pengumpulan: `.venv/bin/python -m app.observer.service amend --note "..."`

Dashboard, dari PC: `ssh -N -L 8765:127.0.0.1:8765 vps-rumah`, lalu buka `http://localhost:8765`. Halaman hanya terbuka di
server itu sendiri, tidak ke internet.

## Catatan perubahan pengumpulan

- 31 Des 2026, jam pertama: Crypto Briefing menutup umpan RSS-nya (sekarang hanya API dengan kunci), padahal sumber itu
  memberi 64% berita lama. Diganti crypto.news, CryptoPotato, NewsBTC, dan Bitcoin Magazine. CoinDesk dibaca lewat FeedBurner.
  Akibatnya, campuran sumber data baru berbeda dari data lama. Prompt, fitur, dan evaluasi tidak berubah.

## Hasil eksplorasi data Desember (31 Desember 2026)

Tidak meluluskan dan tidak menggagalkan apa pun. Kriteria tidak diubah.

- Dibaca: 1.261 dari 1.305 berita (44 terlalu lama atau tanpa waktu terbit). Relevan: 426 (34%).
- **Perbandingan model dengan dan tanpa LLM tidak bisa dihitung.** Jam yang jangka 96 jamnya sudah habis hanya 18–27
  Desember. Setelah data latih dan uji dipisahkan 4 hari, tidak ada blok uji yang memenuhi syarat 48 jam.
- Data itu cukup untuk melatih model bagi blok baru pertama: 1.070 jam-aset, 391 mencapai target.
- **Arah harga justru berlawanan dengan bacaan LLM**, setelah arah pasar dikurangkan (interval 95%):

| Jarak | Searah bacaan LLM | Interval | Periode terpisah |
|---|---|---|---|
| 1 jam | −0,05% | −0,12% s.d. +0,02% | 14 |
| 4 jam | −0,26% | −0,47% s.d. −0,05% | 13 |
| 12 jam | −0,48% | −0,84% s.d. −0,12% | 13 |
| 24 jam | −0,33% | −0,63% s.d. −0,04% | 7 |
| 3 hari | −0,53% | −2,20% s.d. +1,13% | 3 |

Ini tidak dijadikan alasan untuk membalik sinyal: hanya dua minggu, satu keadaan pasar, dan banyak perbandingan sekaligus.
Besarnya pun di bawah biaya 0,8–1,0%. Hasil per aset dan jenis berita ada di dashboard, dengan peringatan yang sama.
