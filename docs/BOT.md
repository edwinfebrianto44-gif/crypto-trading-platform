# Bot Telegram: menerima perintah

Service `bot` menerima pesan dari chat pribadi Anda dan menjawab perintah (milestone M1 dari
[`IMPLEMENTATION_PLAN.md`](upgrade/IMPLEMENTATION_PLAN.md)). Pencatatan dan valuasi portofolio (M2–M3) ada
di [`PORTFOLIO.md`](PORTFOLIO.md).

## Perintah

| Perintah | Jawaban |
|---|---|
| `/status` | Status sistem saat itu: service, database, sumber data, kejadian 24 jam, backup. Isinya sama dengan laporan harian |
| `/start`, `/help` | Bantuan dan daftar perintah |
| `/beli`, `/jual`, `/lengkapi`, `/hapus_transaksi`, `/riwayat`, `/modal`, `/portfolio`, `/profit`, `/detail`, `/catat` | Portofolio ([`PORTFOLIO.md`](PORTFOLIO.md)) |
| `/paper` | Paper trading 30 hari: nilai akun simulasi, benchmark, keputusan terakhir ([`paper-trading/OPERATIONS.md`](paper-trading/OPERATIONS.md)). Hanya membaca |
| Kalimat seperti "saya membeli BTC Rp10.000" | Tafsiran dengan tombol Konfirmasi; tidak ada yang dicatat sebelum dikonfirmasi |
| Perintah lain atau kalimat yang tidak dikenali | Bantuan, dengan keterangan bahwa perintah itu belum dikenal |

Daftar perintah juga muncul di menu aplikasi Telegram, karena bot memasang menu itu lewat `setMyCommands`
setiap kali start. Balasan dikirim sebagai balasan atas pesan Anda.

Tombol (Batalkan, Konfirmasi, Lewati) hanya membawa ID acak dari `pending_actions`. Bot menjawab setiap tekanan
tombol (`answerCallbackQuery`) dan menghapus atau mengganti tombol di pesan itu. Tombol yang sudah dipakai atau
kedaluwarsa tidak mengubah apa pun.

## Aturan keamanan

| Aturan | Perilaku |
|---|---|
| Hanya chat pribadi `TELEGRAM_CHAT_ID`, dari pengguna yang diizinkan | Pesan lain dicatat `rejected` dan tidak dibalas. Jumlahnya muncul di laporan harian |
| Pengguna yang diizinkan | Default: pemilik `TELEGRAM_CHAT_ID`. Bisa diubah lewat `BOT_ALLOWED_USER_IDS`, tetapi balasan selalu dikirim ke `TELEGRAM_CHAT_ID` |
| Grup, channel, pesan terusan, pesan bukan teks, tombol dengan data yang tidak dikenal | Diabaikan (`ignored`) |
| Lebih dari 30 pesan per menit | Kelebihannya diabaikan, dengan satu peringatan per menit |
| Pesan lebih dari 1.000 karakter | Tidak diproses; Anda mendapat pemberitahuan |

## Cara kerja

Service `bot` adalah satu-satunya yang memanggil `getUpdates` (long polling 50 detik). Balasannya lewat
`alerts.outbox`, lalu notifier yang mengirim, sama seperti alert lain.

Setiap update diproses berurutan:

1. Update disimpan di `telegram_updates`, kecuali sudah pernah diterima.
2. Router memutuskan apa yang dilakukan: allowlist, batas laju, lalu perintah.
3. Balasan masuk ke `alerts.outbox` dengan ID event yang diturunkan dari ID update.
4. Update ditandai selesai, lalu offset `getUpdates` disimpan di `bot_state`.

Bila bot mati di tengah langkah itu, Telegram mengirim update yang sama lagi. Update yang sudah selesai hanya
dikonfirmasi ulang. Balasan yang terbit dua kali punya ID yang sama, jadi notifier hanya mengirimnya sekali.

- Database atau Redis mati: update menunggu dan dicoba lagi tanpa batas.
- Error lain: update dicoba sampai 3 kali, lalu ditandai `failed` dan dilewati. Satu update rusak tidak
  menahan update berikutnya.
- Balasan yang tidak terkirim dalam 15 menit tidak dikirim lagi (status `expired`).
- Pesan yang Anda kirim saat bot mati atau laptop tidur disimpan Telegram paling lama 24 jam, lalu dijawab
  setelah bot hidup lagi. Jam di balasan `/status` adalah jam saat dijawab, bukan jam pesan Anda.
- Setelah seminggu tanpa pesan, Telegram memulai nomor update dari angka acak, yang bisa lebih kecil dari
  offset tersimpan. Bot tetap memproses update itu dan menyimpan offset barunya.
- Offset disimpan bersama ID bot. Bila `TELEGRAM_BOT_TOKEN` diganti dengan token bot lain, offset lama tidak
  dipakai.

## Bila ada program lain memakai token yang sama

Telegram hanya mengizinkan satu penerima `getUpdates` per token. Bila ada program lain yang menerima pesan
dengan token ini, atau ada webhook aktif, Telegram menjawab HTTP 409. Bot lalu:

- berhenti polling dan mengirim satu alert "BOT TIDAK BISA MENERIMA PERINTAH";
- mencoba lagi tiap 5 menit (`BOT_CONFLICT_RETRY_S`). Selama itu alert dan laporan tetap terkirim;
- mengirim "BOT MENERIMA PERINTAH LAGI" setelah polling berjalan 15 menit tanpa HTTP 409 (3× jeda
  percobaan ulang).

Alert itu dikirim satu kali per kejadian, juga bila bot di-restart. Jeda 15 menit diperlukan karena dua
program dengan token yang sama bergantian menang: permintaan `getUpdates` yang baru memutus permintaan yang
lama. Tanpa jeda itu, setiap giliran menghasilkan dua pesan. Selama dua program bergantian, perintah Anda
dijawab oleh program yang sedang menang.

Di dalam satu stack, kunci Redis `bot:poller_lock` mencegah dua proses bot polling bersamaan.

Bila Anda tidak menjalankan program lain dengan token itu, kemungkinan token dipakai orang lain. Cabut token
lewat @BotFather (`/revoke`), isi token baru di `.env`, lalu `docker compose up -d notifier bot`.

Pengaman ini hanya mendeteksi pihak lain yang **menerima** pesan. Pihak lain yang hanya **mengirim** pesan
atas nama bot tidak terdeteksi.

## Data

| Tabel | Isi | Retensi |
|---|---|---|
| `telegram_updates` | Satu baris per update: pengirim, chat, teks (maksimal 1.000 karakter), status (`received` / `handled` / `rejected` / `ignored` / `failed`), alasan, percobaan, error | 90 hari, dihapus oleh service `bot` |
| `bot_state` | Offset `getUpdates` dan ID bot pemiliknya | permanen |

## Pengaturan (`.env`)

| Kunci | Default | Arti |
|---|---|---|
| `BOT_ALLOWED_USER_IDS` | kosong (pemilik `TELEGRAM_CHAT_ID`) | ID pengguna yang boleh memberi perintah, dipisah koma |
| `BOT_POLL_TIMEOUT_S` | 50 | Lama long polling (maksimal 50) |
| `BOT_MAX_COMMANDS_PER_MIN` | 30 | Batas laju pesan |
| `BOT_REPLY_TTL_S` | 900 | Batas waktu kirim balasan |
| `BOT_CONFLICT_RETRY_S` | 300 | Jeda percobaan ulang setelah HTTP 409 |
| `BOT_PRICE_REST_BASE` | `https://data-api.binance.vision` | Sumber kurs USDT/IDR untuk valuasi portofolio (Binance, tanpa API key) |

Hanya `BOT_ALLOWED_USER_IDS` yang diteruskan oleh `compose.yaml`. Kunci lain memakai default kecuali
ditambahkan ke bagian `bot` di `compose.yaml`.

## Pemeriksaan

```bash
docker compose ps bot
docker compose logs --tail 50 bot
docker compose exec -T timescaledb psql -U postgres -d crypto_intel \
  -c "SELECT update_id, status, result->>'reason' AS reason, received_at FROM telegram_updates ORDER BY update_id DESC LIMIT 10"
```

Notifier mengirim alert "SERVICE DOWN" bila service `bot` berhenti, sama seperti `ingestor` dan `analysis`.
