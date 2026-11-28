# KlipYerOnline Desktop (Tauri)

Aplikasi desktop untuk pipeline KlipYerOnline: tempel link, pantau progres, tonton hasil clip, lalu upload ke YouTube.

Aplikasi ini **hanya UI + peluncur**. Semua kerja berat tetap dikerjakan pipeline Python di repo ini (`python -m src.pipeline`, `python -m src.upload`), jadi hasilnya sama persis dengan versi CLI dan tetap memakai cache `work/` dan `out/`.

- Ringan: UI berupa HTML/CSS/JS polos (tanpa framework atau bundler), backend Rust kecil, dan memakai WebView2 bawaan Windows.
- Satu job sekaligus, karena GPU-nya cuma 4 GB. Tombol **Batalkan** mematikan Python beserta ffmpeg anaknya.
- Clip diputar langsung dari `out/<id>/`. Aplikasi hanya boleh membaca folder `out/`.

## Kebutuhan

1. Pipeline sudah jalan dari CLI (lihat README utama): `.venv`, ffmpeg, Node.js, dan `.env` kalau mau pakai LLM.
2. Build aplikasinya butuh Rust (MSVC) dan **Visual Studio C++ build tools + Windows 11 SDK**.

## Menjalankan

```powershell
cd app
npm install
npm run dev      # mode pengembangan
npm run build    # installer di app/src-tauri/target/release/bundle/nsis/
```

> Build dari **PowerShell**, bukan Git Bash. `link.exe` bawaan Git Bash menimpa linker MSVC.

Aplikasi mencari folder repo dengan naik dari lokasi `.exe` atau folder kerja sampai ketemu `src/pipeline.py`. Kalau aplikasinya di-install di tempat lain, set env `KLIP_ROOT` ke folder repo.

## Struktur

| File | Isi |
|---|---|
| `ui/index.html`, `ui/style.css`, `ui/app.js` | Halaman: input link + opsi, progres job, daftar project, grid clip 9:16 |
| `src-tauri/src/main.rs` | Perintah: `status`, `start_pipeline`, `start_upload`, `cancel`, `projects`, `open` |
| `src-tauri/tauri.conf.json` | Jendela, CSP, asset protocol |
| `icon.png` | Sumber ikon (logo KY 1024 px) (`npm run icon` untuk membuat ulang `src-tauri/icons/`) |
