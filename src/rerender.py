"""Edit satu clip lalu render ulang hanya clip itu: judul, gaya caption, dan teks caption.

Teks caption diedit per baris (potongan kalimat, lihat `lines`). Timestamp tetap dari whisper:
kalau jumlah kata satu baris tidak berubah, waktunya dipakai 1:1; kalau berubah, waktu dibagi rata di
dalam rentang baris itu. Jadi salah ketik bisa dibetulkan tanpa merusak sinkronisasi.

    python -m src.rerender <video_id> <nomor clip> --edit edit.json
    python -m src.rerender <video_id> <nomor clip> --lines      # cetak baris caption saat ini (JSON)
    python -m src.rerender <video_id> <nomor clip> --delete     # hapus clip (file + entri clips.json)

edit.json: {"title": "...", "captions": "karaoke|pop|standard|none", "lines": ["baris 1", ...],
            "show_title": true|false, "show_note": true|false, "zoom": true|false, "redetect": true|false,
            "look": {"font": "...", "color": "#RRGGBB", "size": "kecil|sedang|besar", "motion": bool, "upper": bool}}
Semua kunci opsional. Clip lama dihapus setelah clip baru jadi; catatan upload YouTube tetap disimpan.
"""
import json
import sys
import warnings
from pathlib import Path

from src.paths import out_dir, work_dir

LINE_GAP = 0.6       # jeda lebih dari ini = baris baru
LINE_WORDS = 8


def lines(words: list[dict]) -> list[list[dict]]:
    """Potong kata jadi baris: putus di jeda, tanda baca akhir, atau kalau sudah 8 kata."""
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= LINE_WORDS or w["start"] - cur[-1]["end"] > LINE_GAP):
            out.append(cur)
            cur = []
        cur.append(w)
        if w["word"].strip()[-1:] in ".?!":
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def line_texts(words: list[dict]) -> list[str]:
    return [" ".join(w["word"].strip() for w in ln) for ln in lines(words)]


def apply_lines(words: list[dict], texts: list[str]) -> list[dict]:
    """Ganti teks per baris dengan teks hasil edit. Jumlah baris harus sama dengan aslinya.
    Baris yang dikosongkan = kata-katanya dihapus dari caption."""
    orig = lines(words)
    if len(texts) != len(orig):
        raise ValueError(f"Jumlah baris berubah ({len(texts)} dari {len(orig)}). "
                         "Edit isi baris saja, jangan tambah atau hapus baris.")
    out = []
    for ln, text in zip(orig, texts):
        new = text.split()
        if not new:
            continue
        if len(new) == len(ln):
            out += [{**w, "word": " " + n} for w, n in zip(ln, new)]
            continue
        a, b = ln[0]["start"], ln[-1]["end"]
        step = (b - a) / len(new)
        out += [{"word": " " + n, "start": round(a + i * step, 3), "end": round(a + (i + 1) * step, 3)}
                for i, n in enumerate(new)]
    return out


def load(video_id: str):
    path = out_dir(video_id) / "clips.json"
    if not path.exists():
        raise SystemExit(f"Belum ada {path}")
    return path, json.loads(path.read_text(encoding="utf-8"))


def rerender(video_id: str, n: int, edit: dict, log=print) -> dict:
    from src.ingest import download_audio
    from src.pipeline import render_clip

    path, info = load(video_id)
    if not 1 <= n <= len(info["clips"]):
        raise SystemExit(f"Clip nomor {n} tidak ada (ada {len(info['clips'])}).")
    old = info["clips"][n - 1]
    ed = old.get("edit")
    if not ed:
        raise SystemExit("Clip ini dibuat sebelum fitur edit ada. Jalankan ulang pipeline untuk video ini dulu.")
    meta = json.loads((work_dir(video_id) / "meta.json").read_text(encoding="utf-8"))
    words = apply_lines(ed["words"], edit["lines"]) if edit.get("lines") is not None else ed["words"]
    title = edit.get("title", old["title"])
    captions = edit.get("captions") or ed["captions"]
    plan = {"start": old["start"], "end": old["end"], "words": words, "punchline": old["punchline"],
            "title": title, "note": edit.get("note", old.get("note", "")), "score": old["score"],
            "hashtags": old.get("hashtags", []),
            "llm_score": old.get("llm_score"), "reason": old["reason"],
            "text": " ".join(w["word"].strip() for w in words)}
    version = int(old.get("version", 1)) + 1
    log(f"render ulang clip {n} (versi {version})")
    audio = download_audio(meta["url"], video_id)
    # kotak facecam yang sama dengan render pertama (deteksi ulang per clip bisa gagal kalau orangnya banyak gerak)
    # "redetect": true di edit.json memaksa deteksi ulang (misalnya setelah deteksi facecam diperbaiki)
    cam = {"box": tuple(ed["cam_box"]), "src": "edit"} if ed.get("cam_box") and not edit.get("redetect") else {}
    new = render_clip(meta, plan, n, cam, audio, ed["effects"], ed["cuts"], ed["layout"], captions,
                      ed["hook"], version=version,
                      show_title=bool(edit.get("show_title", ed.get("show_title", True))),
                      show_note=bool(edit.get("show_note", ed.get("show_note", True))),
                      zoom=bool(edit.get("zoom", ed.get("zoom", True))),
                      look={**(ed.get("look") or {}), **(edit.get("look") or {})},
                      cut_pad=ed.get("cut_pad", "sedang"))
    for k in ("youtube_id", "youtube_privacy"):
        if old.get(k):
            new[k] = old[k]
    info["clips"][n - 1] = new
    path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    if old["file"] != new["file"]:
        (out_dir(video_id) / old["file"]).unlink(missing_ok=True)
    log(f"selesai: {new['file']}")
    return new


def delete_clip(video_id: str, n: int) -> dict:
    """Hapus satu clip: file mp4 dulu (gagal kalau masih dipakai pemutar), baru entrinya di clips.json."""
    path, info = load(video_id)
    if not 1 <= n <= len(info["clips"]):
        raise ValueError(f"Clip nomor {n} tidak ada.")
    clip = info["clips"][n - 1]
    name = Path(clip["file"]).name                  # hanya nama file di dalam out/<id>/
    try:
        (out_dir(video_id) / name).unlink(missing_ok=True)
    except PermissionError as e:
        raise ValueError("File clip masih dipakai program lain. Tutup pemutarnya lalu coba lagi.") from e
    del info["clips"][n - 1]
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {"deleted": name, "left": len(info["clips"])}


def main(argv: list[str]) -> None:
    warnings.filterwarnings("ignore")
    if len(argv) < 3:
        print(__doc__)
        sys.exit(1)
    vid, n = argv[1], int(argv[2])
    if "--delete" in argv:
        try:
            print(json.dumps(delete_clip(vid, n)))
        except ValueError as e:
            print(json.dumps({"error": str(e)}))
        return
    if "--lines" in argv:
        _, info = load(vid)
        clip = info["clips"][n - 1]
        words = (clip.get("edit") or {}).get("words")
        print(json.dumps({"lines": line_texts(words) if words else None, "title": clip["title"],
                          "captions": (clip.get("edit") or {}).get("captions"),
                          "show_title": (clip.get("edit") or {}).get("show_title", True),
                          "show_note": (clip.get("edit") or {}).get("show_note", True),
                          "has_note": bool(clip.get("note")),
                          "zoom": (clip.get("edit") or {}).get("zoom", True),
                          "look": (clip.get("edit") or {}).get("look")}, ensure_ascii=False))
        return
    edit = {}
    if "--edit" in argv:
        edit = json.loads(Path(argv[argv.index("--edit") + 1]).read_text(encoding="utf-8"))
    try:
        rerender(vid, n, edit)
    except ValueError as e:      # jumlah baris berubah dll: pesan untuk aplikasi
        from src.errors import ClipError
        print(ClipError("EDIT_INVALID", str(e), hint=str(e)).line(), flush=True)
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv)
