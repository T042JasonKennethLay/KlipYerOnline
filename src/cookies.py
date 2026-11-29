"""cookies.txt YouTube (opsional) untuk melewati verifikasi "Sign in to confirm you're not a bot".

Disimpan di .secrets/cookies.txt (tidak di-commit). Pakai akun YouTube CADANGAN: cookies akun bisa
ikut kena blokir kalau dipakai untuk download banyak.

yt-dlp menulis ulang file cookies saat selesai, jadi yang diberikan ke yt-dlp selalu salinan sementara,
bukan file aslinya. Isi cookie tidak pernah dicetak ke log.

    python -m src.cookies <path/cookies.txt>    # periksa lalu simpan ke .secrets/cookies.txt
    python -m src.cookies --status
"""
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from src.paths import ROOT

COOKIES = ROOT / ".secrets" / "cookies.txt"
MAX_BYTES = 1024 * 1024


def parse(text: str) -> list[dict]:
    """Baris format Netscape: domain, flag, path, secure, expiry, name, value (dipisah tab)."""
    rows = []
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 7:
            raise ValueError("Bukan format cookies.txt (Netscape). Ekspor ulang dengan ekstensi 'Get cookies.txt LOCALLY'.")
        rows.append({"domain": parts[0], "expiry": int(parts[4] or 0), "name": parts[5]})
    return rows


def check(text: str) -> dict:
    """Validasi isi cookies.txt. Return ringkasan (tanpa nilai cookie). ValueError kalau tidak layak."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("File terlalu besar (maksimal 1 MB).")
    rows = parse(text)
    yt = [r for r in rows if "youtube.com" in r["domain"]]
    if not yt:
        raise ValueError("Tidak ada cookie youtube.com. Ekspor cookies saat sedang membuka youtube.com.")
    now = time.time()
    alive = [r for r in yt if r["expiry"] == 0 or r["expiry"] > now]
    if not alive:
        raise ValueError("Semua cookie YouTube sudah kedaluwarsa. Login ulang lalu ekspor lagi.")
    logged_in = any(r["name"] in ("SID", "__Secure-3PSID", "LOGIN_INFO") for r in alive)
    expiries = [r["expiry"] for r in alive if r["expiry"]]
    return {"count": len(yt), "logged_in": logged_in,
            "expires": time.strftime("%Y-%m-%d", time.localtime(min(expiries))) if expiries else None}


def status() -> dict:
    if not COOKIES.exists():
        return {"present": False}
    try:
        return {"present": True, **check(COOKIES.read_text(encoding="utf-8"))}
    except (OSError, ValueError) as e:
        return {"present": True, "error": str(e)}


def save(text: str) -> dict:
    info = check(text)
    COOKIES.parent.mkdir(parents=True, exist_ok=True)
    tmp = COOKIES.with_suffix(".part")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, COOKIES)
    return info


@contextmanager
def working_copy():
    """Path salinan sementara untuk opsi `cookiefile` yt-dlp, atau None kalau belum ada cookies."""
    if not COOKIES.exists():
        yield None
        return
    d = Path(tempfile.mkdtemp(prefix="klip-cookies-"))
    path = d / "cookies.txt"
    shutil.copyfile(COOKIES, path)
    try:
        yield str(path)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main(argv: list[str]) -> None:
    if len(argv) > 1 and argv[1] != "--status":
        print(json.dumps(save(Path(argv[1]).read_text(encoding="utf-8")), ensure_ascii=False))
    else:
        print(json.dumps(status(), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main(sys.argv)
    except ValueError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        sys.exit(1)
