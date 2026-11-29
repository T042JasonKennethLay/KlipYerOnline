"""Ringkasan video ala daftar isi: bab bertimestamp + poin, ditambah ringkasan singkat seluruh video.

Bab dibuat sekalian saat scan (src.scan) membaca transkrip per 30 menit, jadi tidak ada panggilan LLM
tambahan per bagian. Hanya ringkasan keseluruhan yang butuh satu panggilan kecil.

Dipakai untuk dua hal:
  - konteks per kandidat untuk refine, supaya clip yang butuh konteks diberi catatan singkat atau dibuang
  - tab Ringkasan dan Transkrip di aplikasi desktop (out/<id>/summary.json, out/<id>/transcript.json)

    python -m src.summary <url>      # transkrip + scan kalau belum ada, lalu cetak ringkasannya
"""
import hashlib
import json
import sys

from src.paths import out_dir, work_dir

OVERVIEW_SYSTEM = """You write a short overview of a long video from its chapter list. 2 to 4 sentences:
what the video is, the main things that happen, and how it ends if known. Write in the same language
as the chapter list. Plain description, no hype."""

OVERVIEW_SCHEMA = {
    "type": "object",
    "properties": {"overview": {"type": "string"}},
    "required": ["overview"],
    "additionalProperties": False,
}


def fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def clean_chapters(chapters: list[dict]) -> list[dict]:
    """Urutkan, buang bab tanpa judul, dan gabungkan bab yang mulainya hampir sama (dari dua bagian)."""
    out = []
    for c in sorted(chapters, key=lambda c: c["start"]):
        if not str(c.get("title", "")).strip():
            continue
        c = {"start": float(c["start"]), "title": c["title"].strip(), "summary": c.get("summary", "").strip(),
             "points": sorted(({"t": float(p["t"]), "text": p["text"].strip()} for p in c.get("points", [])
                               if str(p.get("text", "")).strip()), key=lambda p: p["t"])}
        if out and c["start"] - out[-1]["start"] < 30:
            out[-1]["points"] += c["points"]
            continue
        out.append(c)
    return out


def overview(meta: dict, chapters: list[dict]) -> str:
    from src.refine import ask_json

    if not chapters:
        return ""
    lines = "\n".join(f"[{fmt(c['start'])}] {c['title']}: {c['summary']}" for c in chapters)
    prompt = f"Video: {meta['title']} by {meta['channel']}\n\nChapters:\n{lines}"
    key = hashlib.sha1(prompt.encode()).hexdigest()[:10]
    answer, _ = ask_json(OVERVIEW_SYSTEM, prompt, OVERVIEW_SCHEMA, work_dir(meta["id"]) / f"overview_{key}.json")
    return (answer or {}).get("overview", "").strip()


def save_summary(meta: dict, chapters: list[dict], log=print) -> dict:
    chapters = clean_chapters(chapters)
    data = {"video": meta["id"], "title": meta["title"], "channel": meta["channel"],
            "duration": meta["duration"], "overview": overview(meta, chapters), "chapters": chapters}
    (work_dir(meta["id"]) / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                                     encoding="utf-8")
    if chapters:
        log(f"ringkasan: {len(chapters)} bab")
    return data


def load_summary(video_id: str) -> dict | None:
    p = work_dir(video_id) / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def chapter_index(summary: dict | None, t: float) -> int | None:
    chapters = (summary or {}).get("chapters") or []
    idx = None
    for i, c in enumerate(chapters):
        if c["start"] <= t:
            idx = i
    return idx


def context_for(summary: dict | None, t: float) -> str:
    """Teks konteks untuk kandidat di detik t: bab saat ini + bab sebelumnya + poin yang sudah lewat."""
    i = chapter_index(summary, t)
    if i is None:
        return ""
    chapters = summary["chapters"]
    cur = chapters[i]
    parts = []
    if i > 0:
        prev = chapters[i - 1]
        parts.append(f"Previous chapter: {prev['title']}. {prev['summary']}")
    parts.append(f"Current chapter (from {fmt(cur['start'])}): {cur['title']}. {cur['summary']}")
    before = [p["text"] for p in cur["points"] if p["t"] <= t][-3:]
    if before:
        parts.append("Just before this moment: " + " ".join(before))
    return "\n".join(parts)


def publish(video_id: str, segments: list[dict] | None = None) -> None:
    """Salin ringkasan (dan transkrip ringkas tanpa per-kata) ke out/<id>/ untuk aplikasi desktop."""
    summary = load_summary(video_id)
    if summary:
        (out_dir(video_id) / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                                        encoding="utf-8")
    if segments:
        rows = [{"t": round(s["start"], 1), "text": s["text"].strip()} for s in segments if s["text"].strip()]
        (out_dir(video_id) / "transcript.json").write_text(json.dumps(rows, ensure_ascii=False),
                                                           encoding="utf-8")


def main(argv: list[str]) -> None:
    import warnings

    from src.ingest import download_audio, load_or_fetch_metadata
    from src.scan import scan, transcribe_full

    warnings.filterwarnings("ignore")
    if len(argv) < 2:
        print("usage: python -m src.summary <url>")
        sys.exit(1)
    meta = load_or_fetch_metadata(argv[1])
    summary = load_summary(meta["id"])
    segs = transcribe_full(meta["id"], download_audio(meta["url"], meta["id"]), meta["duration"])
    if not summary or not summary.get("chapters"):
        scan(meta, segs, [])
        summary = load_summary(meta["id"])
    publish(meta["id"], segs)
    print(summary.get("overview") or "(tanpa ringkasan keseluruhan)")
    for c in summary.get("chapters", []):
        print(f"\n[{fmt(c['start'])}] {c['title']}\n  {c['summary']}")
        for p in c["points"]:
            print(f"    {fmt(p['t'])}  {p['text']}")


if __name__ == "__main__":
    main(sys.argv)
