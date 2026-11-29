# develop-KO: aplikasi desktop + 9 fitur baru

Rangkuman semua yang ditambahkan di branch `develop-KO` (27 November 2026). Branch ini dibuat dari `develop` dan **belum** di-merge ke `develop`. Sebagian besar perubahan menyentuh file milik KY (lihat [TEAM.md](TEAM.md)), jadi diskusikan dulu dengan KY sebelum dibawa ke `develop`. `src/viewers/` (milik KO) tidak diubah.

## Daftar isi

1. [Gambaran singkat](#gambaran-singkat)
2. [Aplikasi desktop (Tauri)](#aplikasi-desktop-tauri)
3. [Fitur baru](#fitur-baru)
4. [Perbaikan lain](#perbaikan-lain)
5. [Cara pakai](#cara-pakai)
6. [File yang ditambah dan diubah](#file-yang-ditambah-dan-diubah)
7. [Struktur branch](#struktur-branch)
8. [Status tes](#status-tes)
9. [Catatan dan batasan](#catatan-dan-batasan)

---

## Gambaran singkat

| | |
|---|---|
| Aplikasi desktop | Tauri, ringan (proses app sekitar 39 MB RAM), memanggil pipeline Python yang sama |
| Fitur baru | 9 (kanvas blur, gaya caption, YouTube tahan banting, ikuti wajah, AI manual, hook di awal, edit clip, ringkasan + konteks, halaman Pengaturan) |
| Asal fitur | Fitur 1 sampai 7 diadaptasi dari [`DhimasPH/auto-clipper`](https://github.com/DhimasPH/auto-clipper) (lisensi MIT) dan ditulis ulang mengikuti struktur kode kita. Aplikasi Tauri serta fitur 8 dan 9 ide dari KO |
| Kompatibilitas | Semua opsi baru punya default yang sama dengan perilaku lama. `fetch_metadata` (kontrak dengan KO) tidak berubah. `clips.json` hanya bertambah field |
| Dependency baru | Tidak ada di Python. Aplikasi butuh Rust (MSVC) + Windows 11 SDK untuk build |

---

## Aplikasi desktop (Tauri)

Folder `app/`. UI-nya HTML/CSS/JS polos tanpa framework atau bundler. Bagian Rust hanya menjalankan `python -m src.pipeline`, `src.upload`, dan `src.rerender`, meneruskan log-nya ke UI, lalu membaca hasil di `out/`. Satu job sekaligus karena GPU-nya cuma 4 GB.

| Halaman | Isi |
|---|---|
| **Beranda** | Kotak link + opsi (jumlah clip, efek, layout, caption, mode cepat, hook, AI manual, jump cut). Progres per tahap: Metadata, Transkrip, Cari momen, Pilih clip, Render. Tombol Batalkan (Python dan ffmpeg ikut dimatikan). Daftar project dengan thumbnail. Opsi terakhir diingat |
| **Project** | Tab **Clip**: grid 9:16 yang bisa diputar, badge skor AI, judul, catatan konteks, alasan, tombol Edit / Tampilkan file / Salin judul / Sumber / Upload. Tab **Ringkasan** dan **Transkrip** (fitur 8) |
| **Pengaturan** | Lihat fitur 9 |
| **Panel log** | Bisa dibuka-tutup di bawah layar |
| **Kartu error** | Pesan awam + saran + tombol ke Pengaturan, dari baris `KLIP_ERROR` yang dicetak pipeline |

Keamanan: aplikasi hanya boleh memutar dan membuka file di `out/`. Link yang dibuka hanya `https://`. Semua pilihan dari UI dicocokkan ke daftar tetap sebelum jadi argumen CLI.

---

## Fitur baru

| # | Fitur | Gunanya | Cara pakai |
|---|---|---|---|
| 1 | **Kanvas blur** | Video 16:9 utuh di tengah dengan latar blur. HUD game tidak terpotong, cocok untuk VOD tanpa facecam. Blur dikerjakan di 270x480 lalu diperbesar, jadi ringan | Layout "kanvas blur" / `--layout canvas` atau `auto-canvas` |
| 2 | **Gaya caption** | Karaoke 3 kata (default), satu kata besar (pop), kalimat, atau tanpa caption. Aturan anti-overlap: akhir kata tidak melewati awal kata berikutnya, jadi tidak ada teks dobel | Pilihan "Caption" / `--captions karaoke\|pop\|standard\|none` |
| 3 | **YouTube tahan banting** | Setiap panggilan yt-dlp mencoba client bawaan, lalu `web_embedded`, lalu `tv`. Mendukung `cookies.txt` (akun cadangan, yt-dlp hanya menerima salinan sementaranya). Error dikelompokkan jadi kode + pesan awam + saran | Otomatis. Cookies lewat Pengaturan atau `python -m src.cookies <file>` |
| 4 | **Ikuti wajah** | Untuk IRL atau just chatting tanpa facecam tetap. Frame dibaca sekali (2 fps, 640 px), wajah dideteksi YuNet, posisi dihaluskan (deadband 8% + EMA), lalu jadi ekspresi crop `x(t)` (maksimal 40 titik kunci). Ikut timeline jump cut | Layout "ikuti wajah" / `--layout track` atau `auto-track` |
| 5 | **AI manual** | Tanpa API key. Fase 1: satu prompt (instruksi + sampai 15 kandidat + format JSON) ditulis ke `out/<id>/manual_prompt.txt`. Fase 2: jawaban yang ditempel diperiksa (boleh dibungkus ```` ```json ````), lalu clip dirender | Toggle "AI manual" / `--manual`, lalu `--manual --answer <file>` |
| 6 | **Hook di awal** | Momen punchline (2,5 detik sebelum sampai 1 detik sesudah) diputar duluan dengan judul dan boom, lalu kilat putih 0,2 detik, baru clip utama. Hanya untuk clip 10 detik ke atas | Toggle "Hook di awal" / `--hook` |
| 7 | **Edit clip** | Ubah judul, gaya caption, dan teks caption, lalu render ulang hanya clip itu. Teks diedit per baris: jumlah kata sama = timestamp asli, berubah = waktu dibagi rata di baris itu. File baru diberi versi (`_v2`), file lama dihapus, catatan upload YouTube tetap | Tombol "Edit" / `python -m src.rerender <id> <n> --edit edit.json` |
| 8 | **Ringkasan + konteks video** | Bab bertimestamp (judul, ringkasan, 2 sampai 6 poin) dibuat sekalian saat scan, jadi tanpa panggilan LLM tambahan per bagian. Satu panggilan kecil untuk ringkasan keseluruhan. Refine melihat bab tiap kandidat: clip yang butuh satu fakta diberi catatan di layar (4 detik pertama), yang butuh lebih dari itu dibuang | Otomatis saat pipeline jalan dengan LLM (bukan mode cepat) / `python -m src.summary <url>` |
| 9 | **Halaman Pengaturan** | API key Claude/Gemini dan model (disimpan ke `.env`, key tidak pernah ditampilkan lagi). Import `client_secret.json` (harus tipe Desktop app) dan `cookies.txt` ke `.secrets/`. Model whisper. Cek sistem: Python/.venv, ffmpeg, Node.js, GPU | Tombol "Pengaturan" atau klik chip status |
| 10 | **Judul dan zoom bisa dimatikan** | Judul clip yang ditempel di atas video dan zoom punch di momen punchline sekarang opsional (default tetap menyala). Bisa juga dimatikan untuk clip yang sudah jadi lewat Edit | Toggle "Judul di video" dan "Zoom punchline" / `--no-title`, `--no-zoom` / di dialog Edit |
| 11 | **Tampilan baru + logo KY** | Sidebar ala WhatsMonTrack dengan aksen hijau limau dari logo: penanda aktif yang bergeser, tombol pil, tombol kembali bulat, tab segmented, angka ringkasan di Beranda, halaman Project terpisah. Animasi lokal tanpa CDN: Lenis (scroll halus, mouse/trackpad saja), GSAP (angka menghitung naik, kartu muncul, progress bar), Motion (penanda aktif, toast, dialog). Semua mati kalau "kurangi animasi" aktif. Ikon app dibuat dari logo | Otomatis. `npm run vendor` menyalin ulang library, `npm run icon` membuat ulang ikon dari `app/icon.png` |
| 12 | **Caption "sorot"** | Meniru clip referensi: 1-2 baris huruf kapital, bagian yang sedang diucapkan kuning dan lebih besar, sisanya putih lebih kecil. Grup dua baris disorot per baris, grup satu baris per kata | Pilihan "Sorot 2 baris" / `--captions sorot` / di dialog Edit |
| 13 | **Tampilan teks caption + jeda cut** | Font (7 font gratis di `fonts/`, file .ttf/.otf lain otomatis ikut), warna sorot (6 pilihan), ukuran, animasi masuk (grup baru miring 5° lalu lurus dalam 0,2 detik, seperti referensi), huruf kapital. Preview langsung di aplikasi dengan file font aslinya. Jeda yang disisakan di jump cut: rapat 0,06 s, sedang 0,12 s, longgar 0,25 s. Semua ikut tersimpan di `edit` sehingga render ulang memakai gaya yang sama | Bagian "Tampilan teks" dan "Jeda cut" / `--font --cap-color --cap-size --no-cap-motion --mixed-case --cut-pad` / di dialog Edit |
| 14 | **Hapus project dan clip** | Hapus project (`out/<id>`, opsional juga cache audio/transkrip di `work/<id>`) atau satu clip (file + entri `clips.json`, nomor clip lain bergeser). Dialog konfirmasi sendiri dengan fokus awal di Batal. Ditolak selama ada job berjalan. Pemutar video dilepas dulu supaya Windows mengizinkan file dihapus. Clip yang sudah di-upload tetap ada di YouTube | Tombol "Hapus" di halaman project dan ikon tempat sampah di kartu clip / `python -m src.rerender <id> <n> --delete` |
| 15 | **Judul yang rapi** | Aturan judul AI diganti dari gaya Gen Z (huruf kecil, wajib emoji) menjadi kalimat rapi: huruf kapital di awal, ejaan normal, emoji opsional (bawaannya tanpa). `proper_title` memastikan huruf pertama kapital apa pun jawaban AI-nya (judul yang diawali angka dibiarkan). Kunci cache refine/retitle kini ikut instruksinya, jadi aturan baru langsung berlaku saat video diproses ulang | Otomatis |
| 16 | **Catatan konteks bisa dimatikan** | Kotak teks singkat dari AI di 4 detik pertama (fitur 8) sekarang punya toggle sendiri, terpisah dari judul. Di dialog Edit toggle-nya hanya muncul kalau clip memang punya catatan | Toggle "Catatan konteks" / `--no-note` / di dialog Edit |
| 17 | **Facecam tidak memotong kepala** | (a) Facecam dicari sebagai wajah yang paling sering muncul di tempat yang sama, bukan wajah terbesar: di game seperti GTA wajah karakter sering lebih besar dari facecam. (b) Preset kotak per channel hanya dipakai kalau seluruh wajah plus ruang kepala masuk, dan diganti otomatis kalau layout-nya berubah. (c) Kotak otomatis lebih lega: 2,2x tinggi wajah, wajah di 45% dari atas. (d) Kotak disimpan di data edit clip sehingga render ulang memakai kotak yang sama; `"redetect": true` di edit.json memaksa deteksi ulang. (e) Wajah dibuat besar dan jelas: kotak 1,9x tinggi wajah diukur dari atas kepala, tidak naik melewati tepi atas facecam (dicari dari frame median, jadi strip overlay stream tidak ikut), dan panel kamera diperbesar dengan lanczos + sedikit sharpening. Perubahan di `src/reframe.py` milik KY, perlu dibahas sebelum merge ke develop | Otomatis |
| 18 | **Akhir clip tidak memotong kata** | (a) Transkrip untuk LLM dipecah jadi frasa pendek dari timestamp kata (putus di jeda, tanda baca, atau tiap ~3 detik). Segmen Whisper untuk orang yang teriak bisa 10 detik lebih dan putus di tengah kalimat ("...just for her" | "to say thank you"), jadi LLM dulu memilih akhir clip di batas itu. (b) Kata yang sudah dimulai sebelum akhir dari LLM ikut utuh; dulu kata yang lewat batas dibuang tapi video tetap dipotong di sana, jadi kata terakhir kepotong. (c) Sisa setelah kata terakhir tidak masuk ke kata berikutnya. (d) Timestamp akhir kata dari Whisper sering terlalu cepat, jadi saat render titik akhir digeser ke lembah suara pertama setelah kata terakhir (resolusi 20 ms, minimal 4 dB di bawah suara kata), hanya bisa lebih panjang, tidak lebih pendek. (e) Fade-out suara 0,05 detik supaya potongan tidak terdengar "klik" (0,12 detik ternyata ikut memakan ujung kata) | Otomatis |
| 19 | **Judul lebih hidup dan hashtag maksimal** | (a) Aturan judul AI diganti: judul harus hook yang punya energi, bukan deskripsi datar ("Who is this man with Lucia" jadi "Speed got insanely JEALOUS over Lucia 😳"). Boleh satu kata kapital untuk penekanan, "?!" atau "...", kutipan, dan satu emoji di akhir untuk momen lucu atau mengejutkan; dasar tetap sentence case. Emoji dibuang dari judul yang ditempel di video karena libass menggambarnya hitam putih. (b) AI juga memberi 4 sampai 8 hashtag per clip (streamer, game, tokoh, jenis momen), disimpan di `clips.json`. (c) Deskripsi upload berisi tepat 15 hashtag (batas YouTube; lebih dari 15 semuanya diabaikan): streamer, hashtag AI, game dari judul video ("GTA 6" jadi #gta6 #gta), #shorts, tren yang relevan, lalu hashtag umum. Field tags YouTube ikut diisi sampai 450 karakter. #twitch tidak lagi ditambah otomatis | Otomatis |
| 20 | **Video dua orang** | Dua layout baru di `src/duo.py` (file baru, `reframe.py` tidak diubah). (a) `duo`: dua wajah yang stabil di posisinya dicari dari potongan 20 detik (wajah kedua minimal setengah ukuran wajah pertama, jadi poster atau foto di dinding tidak ikut). Wajah besar (podcast): orang kiri di atas, kanan di bawah, 1080x960 masing-masing, caption di sambungannya. Wajah kecil (dua facecam di stream): dua panel 540x640 berdampingan di atas, gameplay di bawah dipotong di posisi yang paling sedikit menabrak kedua facecam. Kalau dua orang tidak ditemukan: kanvas blur. (b) `speaker`: crop 9:16 pindah (cut keras) ke orang yang sedang bicara. Pembicara dibaca dari gerakan area mulut (landmark YuNet, 10 fps) dikurangi gerakan area mata, hanya selama ada kata di transkrip, dihaluskan 1 detik; pindah kalau orang lain 1,5x lebih aktif, minimal 1,5 detik per shot. Kalau keduanya muat dalam satu crop, crop di tengah keduanya. Kalau hanya satu orang (atau podcast multi-kamera): ikuti wajah seperti `track` | Layout "Dua orang: ..." / `--layout duo` / `--layout speaker` |

### Contoh hasil fitur 8

```
[10:20] Ranked
  Main ranked dan kalah terus.
    11:40  kalah 3x
    15:00  rage
```

Catatan di layar untuk clip di bab itu, misalnya: **"setelah kalah 5x berturut-turut"**.

---

## Perbaikan lain

- **Model di `.env` sekarang terpakai.** `CLIP_LLM_MODEL` dan `GEMINI_MODEL` sebelumnya diabaikan karena dibaca sebelum `.env` dimuat (`src/refine.py`).
- **Isi `.env` diteruskan ke setiap job** dari aplikasi, jadi perubahan di Pengaturan langsung berlaku.
- **Kode error yang jelas** (`src/errors.py`): `YT_SIGNIN`, `YT_FORBIDDEN`, `YT_RATE_LIMITED`, `VIDEO_UNAVAILABLE`, `LIVE_NOT_ENDED`, `FORMAT_MISSING`, `NETWORK`, `DISK_FULL`, `FFMPEG_MISSING`, `MANUAL_ANSWER`, `EDIT_INVALID`, `UNKNOWN`.

---

## Cara pakai

### Persiapan

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
ffmpeg -version      # harus ada di PATH
```

### CLI

```powershell
# opsi baru, semuanya opsional
python -m src.pipeline "<url>" --top 3 --layout auto-track --captions pop --hook

# AI manual (tanpa API key)
python -m src.pipeline "<url>" --manual                    # tulis out/<id>/manual_prompt.txt
python -m src.pipeline "<url>" --manual --answer jawaban.txt

# ringkasan bab saja
python -m src.summary "<url>"

# edit lalu render ulang clip nomor 2
python -m src.rerender <id> 2 --lines                      # lihat baris caption sekarang
python -m src.rerender <id> 2 --edit edit.json

# cookies.txt untuk verifikasi YouTube
python -m src.cookies path\ke\cookies.txt
python -m src.cookies --status
```

`edit.json`: `{"title": "...", "captions": "karaoke|pop|standard|none", "lines": ["baris 1", "..."]}`. Semua kunci opsional. Jumlah baris harus sama dengan aslinya.

### Aplikasi desktop

```powershell
cd app
npm install
npm run dev      # mode pengembangan
npm run build    # installer di app/src-tauri/target/release/bundle/nsis/
```

Build dari **PowerShell**, bukan Git Bash (`link.exe` milik Git Bash menimpa linker MSVC). Butuh Rust + Visual Studio C++ build tools + Windows 11 SDK. Aplikasi mencari folder repo dengan naik dari lokasi `.exe` sampai ketemu `src/pipeline.py`; kalau di-install di tempat lain, set env `KLIP_ROOT` ke folder repo. Detail di [app/README.md](app/README.md).

---

## File yang ditambah dan diubah

### Baru

| File | Isi |
|---|---|
| `app/` | Aplikasi Tauri: `ui/index.html`, `ui/style.css`, `ui/app.js`, `src-tauri/src/main.rs`, config, ikon, `README.md` |
| `src/errors.py` | `ClipError`, pengelompokan error, baris `KLIP_ERROR` |
| `src/cookies.py` | Validasi, simpan, status, dan salinan kerja `cookies.txt` |
| `src/summary.py` | Bab, ringkasan keseluruhan, konteks per kandidat, `summary.json` dan `transcript.json` ke `out/` |
| `src/rerender.py` | Edit dan render ulang satu clip |
| `DEVELOP-KO.md` | Dokumen ini |

### Diubah

| File | Perubahan |
|---|---|
| `src/pipeline.py` | Opsi `--layout`, `--captions`, `--hook`, `--manual`, `--answer`. Face tracking, hook, AI manual dua fase, konteks per kandidat. `clips.json` menambah `llm_score`, `note`, `hook`, `version`, `edit`. Baris `KLIP_ERROR` saat gagal |
| `src/render.py` | Layout kanvas blur, crop mengikuti wajah (`track_expr`), `join_hook` (xfade + crossfade audio) |
| `src/captions.py` | Gaya pop dan kalimat, anti-overlap, catatan konteks (`Note`) |
| `src/reframe.py` | Sampling wajah satu kali baca, penghalusan, titik kunci |
| `src/ingest.py` | Semua panggilan yt-dlp lewat `ydl_call` (cookies + fallback client + error jelas) |
| `src/refine.py` | `.env` dimuat sebelum model dibaca, field `context` di jawaban, prompt dan parser AI manual |
| `src/scan.py` | Jawaban scan berisi bab, cache diberi akhiran `_v2` |
| `README.md` | Bagian cookies.txt |
| `.gitignore` | `app/node_modules/`, `app/src-tauri/target/`, `app/src-tauri/gen/` |

---

## Struktur branch

```
develop (tidak diubah)
 └─ develop-KO
     ├─ feat/tauri-app
     ├─ feat/canvas-blur       (1)
     ├─ feat/caption-styles    (2)
     ├─ feat/ytdlp-robust      (3)
     ├─ feat/app-settings      (9)
     ├─ feat/video-context     (8)
     ├─ feat/face-track        (4)
     ├─ feat/manual-ai         (5)
     ├─ feat/hook-intro        (6)
     ├─ feat/clip-edit         (7)
     ├─ feat/overlay-toggles   (10)
     ├─ feat/ui-polish         (11)
     ├─ feat/caption-sorot     (12)
     ├─ feat/caption-look      (13)
     ├─ feat/delete-project    (14)
     ├─ feat/proper-titles     (15)
     ├─ feat/note-toggle       (16)
     ├─ fix/facecam-headroom   (17)
     ├─ fix/clip-end-cut       (18)
     ├─ feat/punchy-titles     (19)
     ├─ chore/ishowspeed-preset
     └─ feat/duo-layout        (20)
```

Branch fitur dibuat berantai (masing-masing dari branch sebelumnya) karena hampir semuanya mengubah `pipeline.py`, lalu di-merge ke `develop-KO` berurutan dengan `--no-ff`. Belum ada yang di-push.

---

## Status tes

| Bagian | Hasil |
|---|---|
| Build Rust + 4 unit test edit `.env` | ✅ lolos, tanpa warning |
| Caption: 4 gaya, tanpa event beririsan | ✅ |
| Klasifikasi error (11 pola) dan validasi cookies | ✅ |
| Parser jawaban AI manual (valid + 6 kasus rusak) | ✅ |
| Edit per baris (1:1, jumlah kata berubah, baris dikosongkan, jumlah baris salah) | ✅ |
| Bab, penggabungan bab, teks konteks, ASS catatan | ✅ |
| Logika face tracking (deadband, EMA, maksimal 40 titik, crop selalu di dalam frame) | ✅ |
| Render video uji: kanvas blur, crop ikuti wajah + jump cut (17 s), hook + sambungan (3,5 + 17,07 - 0,2 = 20,37 s) | ✅ durasi pas, frame dicek visual |
| Pipeline penuh video asli `cbHDLQhCnkM` (26 menit): `--quick --layout auto-track --captions pop --hook` | ✅ 2 clip dalam 338 s, face tracking aktif, render lewat stream |
| Edit + render ulang clip asli | ✅ `clip_02_1142_v2.mp4`, edit salah ditolak `EDIT_INVALID` |
| Render ulang `Z8-mdLbCa4k` clip 1 tanpa judul dan zoom | ✅ `clip_01_1310_v2.mp4`, frame detik 1 dan 10,5 sampai 11,5 dicek: tanpa judul, tanpa zoom |
| Tampilan baru (Beranda, Project, detail project, Pengaturan) | ✅ dirender di Chrome headless dengan data project asli |
| Caption sorot di clip asli (`clip_01_1310_v3.mp4`) | ✅ frame dicek visual |
| 7 font dirender libass, animasi miring, preview font di UI, render ulang clip asli dengan font/warna lain | ✅ |
| **Belum dites** | Jalur LLM asli (fitur 8, catatan konteks, judul AI) karena belum ada API key. Kanvas blur di video asli. Alur AI manual end-to-end. Klik-klik UI aplikasi (Pengaturan, Edit, AI manual, kartu error) |

---

## Catatan dan batasan

- **Cache scan lama tidak terpakai.** Cache sekarang `_v2` karena jawabannya ikut berisi bab, jadi video yang sudah pernah di-scan memanggil LLM lagi sekali.
- **Clip lama tidak bisa diedit.** Clip yang dibuat sebelum fitur 7 tidak punya data edit; jalankan ulang pipeline untuk video itu.
- **Hook dilewati** kalau clip jatuh ke jalur download potongan (bukan stream).
- **AI manual** sengaja tidak memakai scan per 30 menit (video 12 jam bisa butuh puluhan kali salin-tempel); kandidatnya dari puncak sinyal.
- **Emoji di judul** tampil hitam-putih: keterbatasan libass yang sudah ada sejak sebelumnya.
- **Gambar rusak di tes video asli** (`clip_01_322`, sekitar detik 8) berasal dari sumbernya: potongan stream yang disalin tanpa encode ulang juga rusak di titik yang sama.
- **Rust:** jangan upgrade ke 1.100. Menurut changelog repo referensi, versi itu membuat `.exe` Tauri crash di Windows. Sekarang memakai 1.97.
- **cookies.txt:** pakai akun YouTube cadangan, bukan akun utama.
