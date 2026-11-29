"""Satu perintah: link video -> beberapa clip 9:16 dengan caption.

    python -m src.pipeline "<url>" --top 3
    python -m src.pipeline "<url>" --top 3 --quick    # hanya puncak sinyal, lebih cepat

Video tidak diunduh: ffmpeg membaca potongan langsung dari stream YouTube (HLS) dan audio dari
file audio lokal. Semua tahap pakai cache di work/<id>/, jadi kalau ada yang gagal tinggal jalankan ulang.
"""
import argparse
import json
import subprocess
import time
import warnings
from pathlib import Path

from src.boundaries import words_in
from src.captions import SIZES as CAPTION_SIZES, STYLES as CAPTION_STYLES, Look, build_ass, no_emoji
from src.cuts import PADS as CUT_PADS, plan_keep, remap, remap_words, settle_end, total
from src.duo import duo_layout, hard_keys, speaker_track
from src.ingest import (StreamSource, download_audio, download_section, grab_probe, load_or_fetch_metadata,
                        stream_source)
from src.paths import out_dir, work_dir
from src.reframe import preset_or_detect, track_face
from src.refine import manual_prompt, providers, refine, refine_manual, retitle
from src.render import join_hook, render_vertical, video_size
from src.scan import build_candidates, scan, transcribe_full
from src.score import find_candidates
from src.summary import context_for, load_summary
from src.summary import publish as publish_summary
from src.transcribe import transcribe_candidate

MIN_WORDS_PER_SEC = 0.25         # kata/detik di sekitar puncak; di bawah ini = momen hening (butuh VLM, belum ada)
CAPTION_Y = {"cam": 790, "duo-cam": 790, "duo": 960, "center": 1180}     # duo: caption di sambungan dua panel
TITLE_Y = {"cam": 60, "duo-cam": 60, "duo": 60, "center": 260}
# auto        : facecam kalau ketemu, kalau tidak crop tengah (perilaku lama)
# auto-canvas : facecam kalau ketemu, kalau tidak kanvas blur (video 16:9 utuh, HUD game tetap terlihat)
# auto-track  : facecam kalau ketemu, kalau tidak crop yang mengikuti wajah (IRL / just chatting)
# canvas      : selalu kanvas blur      center: selalu crop tengah      track: selalu ikuti wajah
# duo         : dua orang, layar dibagi (podcast: atas-bawah; dua facecam: berdampingan di atas gameplay)
# speaker     : dua orang, kamera pindah ke yang sedang bicara (lihat src.duo)
LAYOUTS = ("auto", "auto-canvas", "auto-track", "canvas", "center", "track", "duo", "speaker")
CANVAS_ZOOM = 1.0
HOOK_PRE, HOOK_POST = 2.5, 1.0     # hook: punchline diputar duluan, 2.5 s sebelum sampai 1 s sesudahnya
HOOK_MIN_CLIP = 10.0               # clip lebih pendek dari ini tidak perlu hook (sudah cepat)
STREAM_TRIES = 3


def fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def peak_candidates(meta: dict, audio, pool: int) -> list[dict]:
    """Mode cepat: hanya puncak sinyal, transkrip 2 menit di sekitar masing-masing."""
    cands = sorted(find_candidates(meta, k=pool), key=lambda c: -c["score"])
    log(f"{len(cands)} kandidat dari sinyal, transkrip satu per satu")
    voiced = []
    for c in cands:
        segs = transcribe_candidate(meta["id"], audio, c["t"])
        n = len(words_in(segs, c["t"] - 30, c["t"] + 30))
        status = "ok" if n / 60 >= MIN_WORDS_PER_SEC else "hening"
        log(f"  {fmt(c['t'])} skor {c['score']:+.2f} ({n} kata di sekitar puncak) {status}")
        if status == "ok":
            voiced.append({**c, "segments": segs})
    return voiced


def scan_candidates(meta: dict, audio, pool: int) -> list[dict]:
    """Mode penuh: transkrip seluruh video, LLM membaca semuanya, puncak sinyal jadi petunjuk."""
    log("transkrip seluruh video")
    segs = transcribe_full(meta["id"], audio, meta["duration"], log)
    peaks = find_candidates(meta, k=min(pool, 30))
    moments = scan(meta, segs, [p["t"] for p in peaks], log)
    publish_summary(meta["id"], segs)
    if not moments:
        return []
    cands = build_candidates(segs, moments, peaks, max_cands=max(30, pool))
    summary = load_summary(meta["id"])
    for c in cands:     # bab tempat kandidat berada: refine menilai apakah clip bisa berdiri sendiri
        c["context"] = context_for(summary, c["t"])
    n_scan = sum(c["src"] == "scan" for c in cands)
    log(f"{len(cands)} kandidat ({n_scan} dari scan LLM, {len(cands) - n_scan} dari sinyal)")
    return cands


class ManualPending(Exception):
    """Mode manual fase 1 selesai: prompt sudah ditulis, menunggu jawaban yang ditempel."""
    def __init__(self, prompt_path, n: int):
        self.prompt_path, self.n = prompt_path, n
        super().__init__(str(prompt_path))


def manual_candidates(meta: dict, audio, pool: int, answer: str | None):
    """Fase 1 (answer None): kandidat dari puncak sinyal, tulis prompt, lalu ManualPending.
    Fase 2: pakai kandidat yang SAMA dengan prompt-nya, terapkan jawaban yang ditempel."""
    store = work_dir(meta["id"]) / "manual_cands.json"
    context = f"Video: {meta['title']} by {meta['channel']}"
    if answer is None:
        cands = peak_candidates(meta, audio, pool)
        if not cands:
            raise RuntimeError("tidak ada kandidat yang berisi omongan")
        store.write_text(json.dumps(cands, ensure_ascii=False), encoding="utf-8")
        path = out_dir(meta["id"]) / "manual_prompt.txt"
        path.write_text(manual_prompt(cands, context), encoding="utf-8")
        raise ManualPending(path, len(cands))
    if not store.exists():
        raise RuntimeError("prompt manual belum dibuat untuk video ini, jalankan --manual tanpa --answer dulu")
    cands = json.loads(store.read_text(encoding="utf-8"))
    try:
        return refine_manual(meta["id"], cands, answer), cands
    except ValueError as e:
        from src.errors import ClipError
        raise ClipError("MANUAL_ANSWER", str(e), hint=str(e)) from None


def plan_clips(meta: dict, top: int, pool: int | None = None, quick: bool = False,
               manual: bool = False, answer: str | None = None) -> list[dict]:
    """Kumpulkan kandidat (scan penuh kalau ada LLM, kalau tidak puncak sinyal), lalu refine.
    manual: tanpa API, prompt disalin ke chat AI lalu jawabannya (answer) ditempel."""
    audio = download_audio(meta["url"], meta["id"])
    pool = pool or top * 3
    if manual:
        clips, cands = manual_candidates(meta, audio, pool, answer)
        mode = "manual"
    else:
        cands = [] if quick or not providers() else scan_candidates(meta, audio, pool)
        if not cands:
            cands = peak_candidates(meta, audio, pool)
        clips, mode = refine(meta["id"], cands, context=f"Video: {meta['title']} by {meta['channel']}")
    log(f"refine ({mode}): {len(clips)} dari {len(cands)} kandidat layak")
    plans = []
    for c in clips[:top]:
        words = words_in(c["segments"], c["start"], c["end"])
        text = " ".join(w["word"] for w in words)
        plans.append({k: v for k, v in c.items() if k != "segments"} | {"words": words, "text": text})
    if mode not in ("heuristik", "manual"):
        plans = retitle(meta["id"], plans, context=f"Video: {meta['title']} by {meta['channel']}")
    for p in plans:
        log(f"  {fmt(p['start'])}-{fmt(p['end'])} ({p['end'] - p['start']:.0f}s) {p['title']!r} {p['reason']}")
    return plans


def facecam(meta: dict, src, s: float, cam_cache: dict):
    """Deteksi sekali per video dari potongan 20 detik. Preset channel dipakai kalau wajahnya cocok."""
    if "box" not in cam_cache:
        if isinstance(src, StreamSource):
            probe = grab_probe(src, s, work_dir(meta["id"]) / f"probe_{int(s)}.mp4")
        else:
            probe = src
        cam_cache["box"], cam_cache["src"] = preset_or_detect(probe, meta["channel"])
        log(f"facecam: {cam_cache['box']} ({cam_cache['src']})")
    return cam_cache["box"]


def text_positions(layout: str, src_size) -> tuple[int, int]:
    """(y caption, y judul) untuk tiap layout. Kanvas: judul di atas video, caption di bawahnya."""
    if layout == "canvas":
        from src.render import canvas_box
        top, bottom = canvas_box(src_size, CANVAS_ZOOM)
        return min(bottom + 150, 1700), max(top - 230, 120)
    return CAPTION_Y.get(layout, CAPTION_Y["center"]), TITLE_Y.get(layout, TITLE_Y["center"])


def words_in_span(words: list[dict], a: float, b: float) -> list[dict]:
    return [w for w in words if w["end"] > a and w["start"] < b]


def value_at(keys: list[tuple[float, float]], t: float) -> float:
    """Nilai titik kunci di detik t (linear di antara titik)."""
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, x0), (t1, x1) in zip(keys, keys[1:]):
        if t <= t1:
            return x0 + (x1 - x0) * (t - t0) / max(t1 - t0, 1e-6)
    return keys[-1][1]


def follow_face(src, s: float, e: float, keep) -> list[tuple[float, float]] | None:
    """Titik kunci face tracking untuk clip [s, e], dipetakan ke timeline setelah jump cut."""
    if isinstance(src, StreamSource):
        args, size = src.video_args(s, e - s), (src.width, src.height)
    else:
        args, size = ["-i", str(src)], video_size(src)
    keys = track_face(args, *size, e - s)
    if not keys:
        return None
    out = []
    for t, cx in keys:
        nt = round(remap(t, keep), 3)
        if out and nt <= out[-1][0]:
            out[-1] = (out[-1][0], cx)      # bagian yang terpotong: ambil posisi terbaru
        else:
            out.append((nt, cx))
    return out


def duo_boxes(meta: dict, src, s: float, cam_cache: dict) -> dict | None:
    """Layout dua orang, dideteksi sekali per video dari potongan 20 detik."""
    if "duo" not in cam_cache:
        probe = grab_probe(src, s, work_dir(meta["id"]) / f"probe_{int(s)}.mp4") if isinstance(src, StreamSource) else src
        cam_cache["duo"] = duo_layout(probe)
        log(f"duo: {cam_cache['duo'] or 'dua orang tidak ditemukan'}")
    return cam_cache["duo"]


def follow_speaker(src, s: float, e: float, keep, words: list[dict]) -> list[tuple[float, float]] | None:
    """Crop yang pindah ke orang yang sedang bicara, dipetakan ke timeline setelah jump cut."""
    if isinstance(src, StreamSource):
        args, size = src.video_args(s, e - s), (src.width, src.height)
    else:
        args, size = ["-i", str(src)], video_size(src)
    speech = [(w["start"] - s, w["end"] - s) for w in words]
    shots = speaker_track(args, *size, e - s, speech)
    if not shots:
        return None
    out: list[tuple[float, float]] = []
    for t, cx in shots:
        nt = round(remap(t, keep), 3)
        if out and nt <= out[-1][0] + 0.05:
            out[-1] = (out[-1][0], cx)      # dua shot jatuh di titik potong yang sama: ambil yang terbaru
        else:
            out.append((nt, cx))
    return hard_keys(out)


def render_clip(meta: dict, plan: dict, idx: int, cam_cache: dict, audio, effects: str = "all",
                cuts: bool = True, layout_pref: str = "auto", captions: str = "karaoke",
                hook: bool = False, version: int = 1, show_title: bool = True, zoom: bool = True,
                look: dict | None = None, cut_pad: str = "sedang", show_note: bool = True) -> dict:
    """effects: "all" (SFX + zoom + lagu), "sfx" (tanpa lagu), atau "none".
    show_title: tempel judul clip di bagian atas video beberapa detik pertama.
    show_note: tampilkan catatan konteks dari AI (kotak gelap di 4 detik pertama) kalau ada.
    zoom: zoom punch di momen punchline (hanya kalau effects bukan "none").
    look: tampilan teks caption (font, color, size, motion, upper; lihat src.captions.Look).
    cut_pad: jeda yang disisakan di jump cut, salah satu CUT_PADS ("rapat", "sedang", "longgar").
    cuts: jump cut di jeda dan bagian diam (src.cuts).
    layout_pref: salah satu LAYOUTS. captions: gaya caption (src.captions.STYLES).
    hook: momen punchline diputar duluan (3-4 s) sebelum clip, disambung kilatan putih.
    version: > 1 untuk render ulang hasil edit (nama file baru, supaya pemutar tidak memakai cache lama)."""
    vid = meta["id"]
    s = plan["start"]
    e = settle_end(plan["words"], plan["end"], audio)
    out = out_dir(vid) / (f"clip_{idx:02d}_{int(s)}.mp4" if version == 1 else f"clip_{idx:02d}_{int(s)}_v{version}.mp4")
    cap = work_dir(vid) / f"cap_{int(s * 100)}.ass"
    punch = plan.get("punchline")
    punch = punch if punch is not None and s <= punch <= e else None
    look = Look.from_dict(look)
    cut_pad = cut_pad if cut_pad in CUT_PADS else "sedang"
    keep = plan_keep(plan["words"], s, e, audio, punch, CUT_PADS[cut_pad]) if cuts else [(0.0, e - s)]
    new_dur = total(keep)
    use_hook = hook and punch is not None and e - s >= HOOK_MIN_CLIP
    hook_span = (max(s, punch - HOOK_PRE), min(e, punch + HOOK_POST)) if use_hook else None
    hook_info: dict = {}
    # emoji di judul untuk YouTube saja: libass menggambarnya hitam putih, jadi di video dibuang
    title = no_emoji(plan.get("title", "")) if show_title else ""

    def render(src, offset: float) -> None:
        box = facecam(meta, src, s, cam_cache) if layout_pref.startswith("auto") else None
        track = None
        duo = duo_boxes(meta, src, s, cam_cache) if layout_pref == "duo" else None
        if layout_pref == "speaker":
            track = follow_speaker(src, s, e, keep, plan["words"])
            log(f"  speaker: {len(track) // 2 + 1} shot" if track else "  speaker: hanya satu orang, ikuti wajah")
        if not box and not duo and not track and layout_pref in ("auto-track", "track", "speaker"):
            track = follow_face(src, s, e, keep)
            log(f"  face tracking: {len(track)} titik kunci" if track else "  face tracking: wajah tidak cukup, crop tengah")
        layout = ("cam" if box else ("duo" if duo["mode"] == "stack" else "duo-cam") if duo else "track" if track
                  else "canvas" if layout_pref in ("canvas", "auto-canvas", "duo") else "center")
        cam_cache["layout"] = layout
        size = (src.width, src.height) if isinstance(src, StreamSource) else None
        cap_y, title_y = text_positions(layout, size)
        with_hook = hook_span is not None and isinstance(src, StreamSource)
        build_ass(remap_words(plan["words"], s, keep), s, s + new_dur, cap, pos=(540, cap_y),
                  title="" if with_hook else title,       # dengan hook, judul tampil di hook
                  title_y=title_y, style=captions, note=plan.get("note", "") if show_note else "",
                  note_y=650 if layout in ("cam", "duo-cam") else None,     # cam: tepat di bawah panel kamera, tidak menutupi wajah
                  look=look)
        canvas = CANVAS_ZOOM if layout == "canvas" else None
        fx = None if effects == "none" else {
            "punch": remap(punch - s, keep) if punch is not None else None,
            "seed": int(s), "music": effects == "all", "zoom": zoom}
        main_out = work_dir(vid) / f"main_{int(s * 100)}.mp4" if with_hook else out
        if isinstance(src, StreamSource):
            render_vertical(src, main_out, cap, box, s, e, fx=fx, keep=keep, canvas=canvas, track=track, duo=duo)
        else:
            if hook_span:
                log("  hook dilewati (sumber hasil download, bukan stream)")
            render_vertical(src, main_out, cap, box, fx=fx, keep=keep, canvas=canvas, track=track, duo=duo)
        if with_hook:
            hs, he = hook_span
            hcap = work_dir(vid) / f"hookcap_{int(s * 100)}.ass"
            build_ass(words_in_span(plan["words"], hs, he), hs, he, hcap, pos=(540, cap_y),
                      title=title, title_y=title_y, style=captions, look=look)
            # tracking di hook: tahan posisi wajah saat punchline (hook pendek, kamera diam lebih enak)
            htrack = [(0.0, value_at(track, remap(punch - s, keep)))] if track else None
            hfx = None if effects == "none" else {"punch": punch - hs, "seed": int(s) + 1, "music": False,
                                                    "zoom": zoom}
            hook_out = work_dir(vid) / f"hook_{int(s * 100)}.mp4"
            render_vertical(src, hook_out, hcap, box, hs, he, fx=hfx, canvas=canvas, track=htrack, duo=duo)
            hook_info["duration"] = join_hook(hook_out, main_out, out)
            hook_info["span"] = [round(hs, 2), round(he, 2)]

    for attempt in range(STREAM_TRIES):
        try:
            render(stream_source(meta["url"], audio, refresh=attempt > 0), s)
            how = "stream"
            break
        except subprocess.CalledProcessError:
            log(f"  stream gagal (percobaan {attempt + 1}/{STREAM_TRIES}), ambil link baru")
    else:
        log("  fallback: download potongan dulu")
        render(download_section(meta["url"], vid, s, e, f"raw_{int(s * 100)}_{int(e * 100)}"), 0)
        how = "download"
    layout = cam_cache.get("layout", "center")
    return {"file": str(out.name), "start": s, "end": e, "duration": round(hook_info.get("duration", new_dur), 2),
            "hook": hook_info.get("span"),
            "cut": round(e - s - new_dur, 2), "score": plan["score"], "llm_score": plan.get("llm_score"),
            "layout": layout, "title": plan["title"], "punchline": plan["punchline"], "reason": plan["reason"],
            "source": how, "link": f"https://youtu.be/{vid}?t={int(s)}", "text": plan["text"],
            "note": plan.get("note", ""), "hashtags": plan.get("hashtags", []), "version": version,
            # semua yang dibutuhkan src.rerender untuk membuat ulang clip ini setelah diedit
            "edit": {"words": [{"word": w["word"], "start": round(w["start"], 3), "end": round(w["end"], 3)}
                               for w in plan["words"]],
                     "effects": effects, "cuts": cuts, "layout": layout_pref, "captions": captions, "hook": hook,
                     "show_title": show_title, "zoom": zoom, "look": look.to_dict(), "cut_pad": cut_pad,
                     "show_note": show_note, "cam_box": cam_cache.get("box")}}


def run(url: str, top: int = 3, pool: int | None = None, effects: str = "all",
        quick: bool = False, cuts: bool = True, layout: str = "auto", captions: str = "karaoke",
        manual: bool = False, answer: str | None = None, hook: bool = False,
        show_title: bool = True, zoom: bool = True, look: dict | None = None,
        cut_pad: str = "sedang", show_note: bool = True) -> list[dict]:
    t0 = time.time()
    meta = load_or_fetch_metadata(url)
    log(f"{meta['title']} ({meta['channel']}, {fmt(meta['duration'])})")
    plans = plan_clips(meta, top, pool, quick, manual, answer)
    audio = download_audio(meta["url"], meta["id"])
    cam_cache: dict = {}
    clips = []
    for i, p in enumerate(plans, 1):
        t = time.time()
        clips.append(render_clip(meta, p, i, cam_cache, audio, effects, cuts, layout, captions, hook,
                                 show_title=show_title, zoom=zoom, look=look, cut_pad=cut_pad,
                                 show_note=show_note))
        log(f"render clip {i}/{len(plans)}: {fmt(p['start'])}-{fmt(p['end'])} "
            f"via {clips[-1]['source']} ({time.time() - t:.0f} s)")
    summary = out_dir(meta["id"]) / "clips.json"
    keep_uploads(summary, clips)
    summary.write_text(json.dumps({"video": meta["id"], "title": meta["title"], "channel": meta["channel"],
                                   "clips": clips},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"selesai: {len(clips)} clip di out/{meta['id']}/ ({time.time() - t0:.0f} s)")
    return clips


def keep_uploads(summary, clips: list[dict]) -> None:
    """Jalan ulang menimpa clips.json. Bawa catatan upload lama supaya clip yang sama tidak di-upload dua kali."""
    if not summary.exists():
        return
    old = {(c["start"], c["end"]): c for c in json.loads(summary.read_text(encoding="utf-8"))["clips"]}
    for c in clips:
        prev = old.get((c["start"], c["end"]))
        if prev and prev.get("youtube_id"):
            c["youtube_id"], c["youtube_privacy"] = prev["youtube_id"], prev.get("youtube_privacy")


def main() -> None:
    warnings.filterwarnings("ignore")
    ap = argparse.ArgumentParser(description="Link video -> clip 9:16 dengan caption")
    ap.add_argument("url")
    ap.add_argument("--top", type=int, default=3, help="jumlah clip (default 3)")
    ap.add_argument("--pool", type=int, help="jumlah kandidat yang ditranskrip (default top x 3)")
    ap.add_argument("--effects", choices=["all", "sfx", "none"], default="all",
                    help="all = SFX + zoom + lagu (default), sfx = tanpa lagu, none = polos")
    ap.add_argument("--quick", action="store_true",
                    help="hanya puncak sinyal, tanpa transkrip dan scan LLM seluruh video (lebih cepat)")
    ap.add_argument("--no-cuts", action="store_true", help="tanpa jump cut (jeda dan diam tidak dipotong)")
    ap.add_argument("--layout", choices=LAYOUTS, default="auto",
                    help="auto = facecam atau crop tengah (default), auto-canvas = facecam atau kanvas blur, "
                         "auto-track = facecam atau ikuti wajah, canvas = selalu kanvas blur, "
                         "center = selalu crop tengah, track = selalu ikuti wajah, "
                         "duo = dua orang dengan layar dibagi, speaker = dua orang, kamera ikut yang bicara")
    ap.add_argument("--captions", choices=CAPTION_STYLES, default="karaoke",
                    help="karaoke = 3 kata, kata aktif kuning (default), pop = satu kata besar, "
                         "standard = kalimat pendek putih, sorot = 1-2 baris, yang diucapkan kuning, "
                         "none = tanpa caption")
    ap.add_argument("--hook", action="store_true",
                    help="putar momen punchline (3-4 s) duluan di awal clip, disambung kilatan putih")
    ap.add_argument("--no-title", action="store_true", help="tanpa judul clip di bagian atas video")
    ap.add_argument("--no-note", action="store_true", help="tanpa catatan konteks dari AI di awal clip")
    ap.add_argument("--no-zoom", action="store_true", help="tanpa zoom punch di momen punchline")
    ap.add_argument("--font", help="font caption: nama family dari `python -m src.captions --fonts`")
    ap.add_argument("--cap-color", help="warna sorot caption, #RRGGBB (bawaan #FFC31F)")
    ap.add_argument("--cap-size", choices=list(CAPTION_SIZES), default="sedang", help="ukuran caption")
    ap.add_argument("--no-cap-motion", action="store_true", help="caption tanpa animasi masuk")
    ap.add_argument("--mixed-case", action="store_true", help="caption tidak dipaksa huruf kapital")
    ap.add_argument("--cut-pad", choices=list(CUT_PADS), default="sedang",
                    help="jeda yang disisakan di jump cut: rapat, sedang (bawaan), longgar")
    ap.add_argument("--manual", action="store_true",
                    help="tanpa API key: tulis prompt ke out/<id>/manual_prompt.txt untuk ChatGPT/Gemini, "
                         "lalu jalankan ulang dengan --answer <file jawaban>")
    ap.add_argument("--answer", help="file berisi jawaban AI yang ditempel (mode --manual fase 2)")
    ap.add_argument("--upload", choices=["private", "unlisted", "public"],
                    help="langsung upload ke YouTube kamu dengan privasi ini (lihat src/upload.py)")
    args = ap.parse_args()
    try:
        answer = Path(args.answer).read_text(encoding="utf-8") if args.answer else None
        clips = run(args.url, args.top, args.pool, args.effects, args.quick, not args.no_cuts, args.layout,
                    args.captions, args.manual or answer is not None, answer, args.hook,
                    not args.no_title, not args.no_zoom,
                    {"font": args.font, "color": args.cap_color, "size": args.cap_size,
                     "motion": not args.no_cap_motion, "upper": not args.mixed_case},
                    args.cut_pad, not args.no_note)
    except ManualPending as m:     # bukan error: aplikasi menampilkan prompt lalu menunggu jawaban
        log(f"prompt manual siap ({m.n} kandidat): {m.prompt_path}")
        print("KLIP_MANUAL " + json.dumps({"prompt": str(m.prompt_path), "candidates": m.n}), flush=True)
        return
    except KeyboardInterrupt:
        raise
    except Exception as e:      # satu baris yang bisa dibaca aplikasi desktop, traceback tetap di stderr
        import sys
        import traceback

        from src.errors import classify
        traceback.print_exc()
        err = classify(e)
        log(f"gagal: {err.title}. {err.hint}")
        print(err.line(), flush=True)
        sys.exit(2)
    for c in clips:
        print(f"  {c['file']}  {c['duration']:.0f}s  {c['layout']:<6}  {c['link']}  {c['title']}")
        print(f"      {c['text'][:110]}")
    if args.upload and clips:
        from src.ingest import fetch_metadata
        from src.upload import upload_clips

        log(f"upload {len(clips)} clip ({args.upload})")
        upload_clips(fetch_metadata(args.url)["id"], args.upload, log=log)


if __name__ == "__main__":
    main()
