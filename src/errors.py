"""Error yang bisa dipahami: kode tetap + pesan awam + saran, teks asli disimpan di `technical`.

Pipeline mencetak satu baris `KLIP_ERROR {json}` saat gagal, dibaca aplikasi desktop untuk kartu error.
"""
import json
import re

# kode: (judul, saran, bisa_dicoba_client_lain)
CODES = {
    "YT_SIGNIN": ("YouTube minta verifikasi (\"bukan bot\")",
                  "Simpan cookies.txt dari akun YouTube CADANGAN di Pengaturan, lalu coba lagi.", True),
    "YT_FORBIDDEN": ("YouTube menolak akses ke video (403)",
                     "Biasanya sementara. Coba lagi beberapa menit lagi, atau simpan cookies.txt di Pengaturan.", True),
    "YT_RATE_LIMITED": ("Terlalu banyak permintaan ke YouTube",
                        "Tunggu sekitar 15-60 menit sebelum mencoba lagi.", False),
    "VIDEO_UNAVAILABLE": ("Video tidak tersedia",
                          "Video privat, dihapus, dibatasi umur/wilayah, atau link salah. Cek link-nya di browser.", False),
    "LIVE_NOT_ENDED": ("Live stream masih berjalan",
                       "Tunggu sampai live selesai dan VOD-nya tersedia.", False),
    "FORMAT_MISSING": ("Format video yang dibutuhkan tidak ada",
                       "Coba lagi nanti; kalau tetap gagal, perbarui yt-dlp (pip install -U yt-dlp).", True),
    "NETWORK": ("Koneksi internet bermasalah", "Cek koneksi lalu jalankan ulang. Hasil yang sudah ada tetap tersimpan.", True),
    "DISK_FULL": ("Disk penuh", "Kosongkan ruang disk (folder work/ bisa dihapus dengan aman), lalu jalankan ulang.", False),
    "FFMPEG_MISSING": ("ffmpeg tidak ditemukan", "Pasang ffmpeg (winget install Gyan.FFmpeg) lalu buka ulang aplikasi.", False),
    "MANUAL_ANSWER": ("Jawaban AI belum bisa dipakai", "Periksa jawaban yang ditempel lalu coba lagi.", False),
    "EDIT_INVALID": ("Hasil edit belum bisa dipakai", "Periksa teks caption lalu coba lagi.", False),
    "UNKNOWN": ("Terjadi kesalahan", "Lihat log untuk detailnya, lalu jalankan ulang (hasil sebelumnya memakai cache).", True),
}

# urutan penting: yang lebih spesifik dulu
PATTERNS = [
    ("DISK_FULL", r"no space left|disk full|errno 28|not enough space"),
    ("FFMPEG_MISSING", r"ffmpeg.*(not found|not installed)|no such file.*ffmpeg|\[winerror 2\].*ffmpeg"),
    ("YT_RATE_LIMITED", r"http error 429|too many requests|rate.?limit"),
    ("YT_SIGNIN", r"sign in to confirm|not a bot|confirm your age|use --cookies"),
    ("FORMAT_MISSING", r"requested format is not available"),
    ("LIVE_NOT_ENDED", r"this live event will begin|is live now|premieres in|live stream.*not.*finished"),
    ("VIDEO_UNAVAILABLE", r"video unavailable|private video|has been removed|is not available|"
                          r"members-only|copyright|no video formats found|unsupported url|incomplete youtube id"),
    ("YT_FORBIDDEN", r"http error 403|forbidden|403"),
    ("NETWORK", r"getaddrinfo|timed out|connection (reset|refused|aborted)|temporary failure|"
                r"network is unreachable|remote end closed"),
]


class ClipError(Exception):
    def __init__(self, code: str, technical: str = "", hint: str = ""):
        self.code = code if code in CODES else "UNKNOWN"
        self.title, self.hint, self.retryable = CODES[self.code]
        self.hint = hint or self.hint
        self.technical = technical.strip()[-1500:]
        super().__init__(f"{self.title}: {self.hint}")

    def to_dict(self) -> dict:
        return {"code": self.code, "title": self.title, "hint": self.hint, "technical": self.technical}

    def line(self) -> str:
        return "KLIP_ERROR " + json.dumps(self.to_dict(), ensure_ascii=False)


def classify(exc: BaseException | str) -> ClipError:
    if isinstance(exc, ClipError):
        return exc
    text = str(exc)
    if isinstance(exc, FileNotFoundError) and "ffmpeg" in text.lower() + str(getattr(exc, "filename", "")).lower():
        return ClipError("FFMPEG_MISSING", text)
    low = re.sub(r"\x1b\[[0-9;]*m", "", text).lower()
    for code, pat in PATTERNS:
        if re.search(pat, low):
            return ClipError(code, text)
    return ClipError("UNKNOWN", text)
