"""Pilih kandidat yang benar-benar menarik dan tentukan batas clip yang pas.

LLM membaca transkrip semua kandidat sekaligus, membuang yang membosankan, lalu memilih awal (hook),
akhir (setelah punchline), detik punchline, dan judul. Provider dicoba berurutan sesuai key di .env:
    ANTHROPIC_API_KEY  -> Claude (bayar per pemakaian)
    GEMINI_API_KEY     -> Gemini (ada free tier)
Kalau semua gagal atau tidak ada key: heuristik, batas kalimat lebih ketat dan punchline = detik paling keras.

    python -m src.refine <video_id>      # pakai transcript_*.json yang sudah ada di work/<id>/
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import numpy as np

from src.boundaries import snap_to_sentences, words_in
from src.paths import ROOT, work_dir


def load_env() -> None:
    """Baca .env sederhana (KEY=VALUE) tanpa menimpa env yang sudah ada."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()       # sebelum membaca model, supaya CLIP_LLM_MODEL / GEMINI_MODEL di .env ikut terpakai
CLAUDE_MODEL = os.getenv("CLIP_LLM_MODEL", "claude-opus-5-5")
# Model pertama yang tidak sibuk yang dipakai (free tier sering kena 503/429 saat ramai).
GEMINI_MODELS = [m for m in [os.getenv("GEMINI_MODEL"), "gemini-3.5-flash", "gemini-3.8-flash",
                             "gemini-flash-latest", "gemini-flash-lite-latest"] if m]
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
MIN_LEN, MAX_LEN = 6.0, 60.0
TAIL = 0.35          # sisa sedikit setelah kata terakhir supaya tidak kepotong
END_GRACE = 0.15     # kata yang mulai sesaat setelah `end` dari LLM tetap ikut
PHRASE_GAP, PHRASE_MAX = 0.35, 3.0   # pemecah transkrip jadi frasa untuk prompt LLM

SYSTEM = """You edit livestream VODs into vertical short clips (TikTok, YouTube Shorts).
You get transcripts of candidate moments that were picked because the audio got loud.
Loud does not mean good: many are ordinary talk, game sounds, chess, music, or sponsor reads.

For every candidate decide:
- keep: true only if a stranger scrolling Shorts would understand it without context and get a
  payoff (a joke, a reaction, a fail, a rage moment, a surprising line). Reject ads, sponsor
  reads, idle chat, reading chat names, singing along, and moments that need earlier context.
- score: 0 to 10, how likely it is to hold a viewer to the end.
- start: absolute second where the clip should begin. Start on the setup line that hooks the
  viewer, never in the middle of a sentence, and skip dead air before it.
- end: absolute second right after the payoff and the immediate reaction. Cut as soon as the
  energy drops.
- punchline: absolute second of the single funniest or loudest beat (a sound effect goes there).
- title: Shorts title, 3 to 9 words, at most 60 characters. TITLE_RULES
- hashtags: 4 to 8 hashtags for this clip, lowercase, letters and digits only, no # sign, no "shorts".
  Mix the streamer's name (as fans search it), the game or topic, the people or characters in the
  clip, and the kind of moment (funny, rage, jealous, fail...). Only things that are really in the
  clip or the video title.
- reason: one short sentence.
- context: some candidates come with <video_context> (the chapter they are in and what happened just
  before). Use it to judge whether the clip stands on its own. If a stranger needs exactly one fact to
  get the joke or the stakes, keep the clip and write that fact as context: a neutral note of at most
  12 words, in the language of the transcript, shown on screen at the start (for example "after
  losing 5 ranked games in a row" or "his chat bet he could not do it"). If it needs more than one
  fact, set keep to false. Otherwise context is an empty string. Never put the punchline in context.

Length must follow the content, not a target. A quick reaction can be 7 to 15 seconds, a normal
bit 15 to 30, a story up to 60. Shorter is better whenever the payoff still lands; clips that drag
lose viewers. Use only times that appear in the transcript."""

TITLE_RULES = """A title is a hook with energy, never a flat description
  of what happens: "Who is this man with Lucia" or "He talks about his car" are flat and get skipped.
  Sell the reaction, the stakes, or the best line: show the streamer's emotion (jealous, scared,
  furious, shocked), use the streamer's short name when it helps, or quote the funniest line.
  Tools, use them when they fit: one key word in CAPS for emphasis (at most one word), "?!" or "..."
  at the end, a quoted line. One emoji at the end for funny or shocking moments (like 💀 😭 😳 🔥),
  none for serious ones. Base capitalization is sentence case: a capital first letter, names
  capitalized, never all lowercase, never the whole title in caps. Shapes that work (templates
  only, never copy them word for word): "He was NOT ready for that answer 💀", "\\"I am never playing this
  again\\" 😭", "Chat made him regret this instantly", "Bro got JEALOUS over a video game".
  Every title must point at something specific in its own clip (a person, object, place, or line).
  Never use slurs or censored slurs (like n****). No hashtags in the title. Do not invent things
  that are not in the transcript."""
SYSTEM = SYSTEM.replace("TITLE_RULES", TITLE_RULES)

SCHEMA = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "keep": {"type": "boolean"},
                    "score": {"type": "integer"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "punchline": {"type": "number"},
                    "title": {"type": "string"},
                    "reason": {"type": "string"},
                    "context": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "keep", "score", "start", "end", "punchline", "title", "reason", "context",
                             "hashtags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clips"],
    "additionalProperties": False,
}


def clean_tags(tags, limit: int = 8) -> list[str]:
    """Hashtag dari AI jadi huruf kecil tanpa # dan spasi, unik, tanpa "shorts" (selalu ditambah sendiri)."""
    out = []
    for t in tags if isinstance(tags, list) else []:
        t = re.sub(r"[^0-9a-z]", "", str(t).lower())
        if t and t != "shorts" and len(t) <= 30 and t not in out:
            out.append(t)
    return out[:limit]


def proper_title(title: str) -> str:
    """Rapikan judul dari AI: spasi tunggal, huruf pertama kapital (juga kalau diawali tanda kutip).
    Sisanya dibiarkan, supaya nama dan singkatan (TK, M&A) tidak rusak."""
    t = " ".join(str(title).split())
    i = len(t) - len(t.lstrip("\"'“‘(«"))           # lewati tanda kutip pembuka saja
    if i < len(t) and t[i].isalpha():                  # diawali angka ("10 juta"): biarkan
        t = t[:i] + t[i].upper() + t[i + 1:]
    return t


def providers() -> list[str]:
    """Provider LLM yang key-nya ada, urut prioritas."""
    load_env()
    out = []
    if os.getenv("ANTHROPIC_API_KEY"):
        try:
            import anthropic  # noqa: F401
            out.append("claude")
        except ImportError:
            pass
    if os.getenv("GEMINI_API_KEY"):
        out.append("gemini")
    return out


# ---------- bantuan umum ----------

def loud_peak(video_id: str, start: float, end: float) -> float:
    """Detik paling keras di dalam clip (dari loudness.npy), dipakai sebagai punchline cadangan."""
    p = work_dir(video_id) / "loudness.npy"
    if not p.exists():
        return (start + end) / 2
    loud = np.load(p)
    a, b = int(start), min(int(end) + 1, len(loud))
    if b <= a:
        return (start + end) / 2
    return float(a + int(np.argmax(loud[a:b])))


def snap_to_words(segments: list[dict], start: float, end: float) -> tuple[float, float]:
    """Rapatkan batas ke kata: mulai di kata pertama, selesai sedikit setelah kata terakhir.

    Kata yang sudah dimulai sebelum `end` ikut utuh (dulu kata yang lewat `end` + 0.5 s dibuang,
    padahal video tetap dipotong di `end`, jadi kata terakhir kepotong di tengah). Sisa setelah
    kata terakhir tidak boleh masuk ke kata berikutnya: kalau streamer masih lanjut bicara, clip
    berhenti tepat sebelum kata berikutnya (render memberi fade-out singkat).
    """
    words = sorted((w for s in segments for w in s.get("words", [])), key=lambda w: w["start"])
    inside = [w for w in words if w["start"] >= start - 0.3 and w["start"] < end + END_GRACE]
    if not inside:
        return start, end
    last = inside[-1]
    nxt = next((w["start"] for w in words if w["start"] >= last["end"] and w is not last), None)
    tail = TAIL if nxt is None else max(0.0, min(TAIL, nxt - last["end"]))
    return round(inside[0]["start"], 2), round(last["end"] + tail, 2)


def clamp_len(start: float, end: float, peak: float) -> tuple[float, float]:
    if end - start > MAX_LEN:
        start = max(start, peak - MAX_LEN / 2)
        end = start + MAX_LEN
    if end - start < MIN_LEN:
        end = start + MIN_LEN
    return start, end


def phrases(segments: list[dict]) -> list[tuple[float, float, str]]:
    """Pecah transkrip jadi frasa pendek dari timestamp kata.

    Segmen Whisper untuk orang yang teriak tanpa jeda bisa 10 detik lebih dan putus di tempat acak
    ("...just for her" | "to say thank you"), jadi LLM memilih `end` di batas segmen itu dan
    punchline-nya terpotong. Frasa putus di jeda, tanda baca akhir kalimat, atau tiap ~3 detik.
    """
    out = []
    for s in segments:
        words = s.get("words") or []
        if not words:
            out.append((s["start"], s["end"], s["text"].strip()))
            continue
        cur: list[dict] = []
        for w, nxt in zip(words, [*words[1:], None]):
            cur.append(w)
            if (nxt is None or nxt["start"] - w["end"] >= PHRASE_GAP or w["word"].strip()[-1:] in ".?!"
                    or w["end"] - cur[0]["start"] >= PHRASE_MAX):
                out.append((cur[0]["start"], cur[-1]["end"], " ".join(x["word"].strip() for x in cur)))
                cur = []
    return out


def render_transcript(segments: list[dict]) -> str:
    return "\n".join(f"[{a:.1f}-{b:.1f}] {t}" for a, b, t in phrases(segments))


# ---------- jalur heuristik ----------

def heuristic(video_id: str, cands: list[dict]) -> list[dict]:
    """Tanpa LLM: batas kalimat lebih rapat (bukan 35 s rata), panjang ikut isi omongan."""
    out = []
    for c in cands:
        segs = c["segments"]
        peak = loud_peak(video_id, c["t"] - 10, c["t"] + 10)
        start, end = snap_to_sentences(peak, segs, pre=8, post=5, min_len=8, max_len=45)
        start, end = snap_to_words(segs, start, end)
        out.append({**c, "start": start, "end": end, "punchline": loud_peak(video_id, start, end),
                    "title": "", "reason": "heuristik", "llm_score": None, "note": ""})
    return sorted(out, key=lambda c: -c["score"])


# ---------- jalur LLM ----------

def build_prompt(cands: list[dict]) -> str:
    blocks = [f"<candidate id=\"{i}\" center=\"{c['t']}\">\n"
              + (f"<video_context>\n{c['context']}\n</video_context>\n" if c.get("context") else "")
              + f"{render_transcript(c['segments'])}\n</candidate>"
              for i, c in enumerate(cands)]
    from src.trends import title_examples

    examples = title_examples()
    style = ("Titles of top performing clip Shorts right now (hook ideas only: do not copy them, and ignore "
             "their casing and emojis, the title rules above win):\n"
             + "\n".join(f"- {t}" for t in examples) + "\n\n") if examples else ""
    return (style + "Candidates (times are absolute seconds in the VOD):\n\n" + "\n\n".join(blocks)
            + "\n\nReturn one entry per candidate id.")


def ask_claude(system: str, prompt: str, schema: dict) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    resp = client.beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude menolak: {resp.stop_details}")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("jawaban Claude terpotong (max_tokens)")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def ask_gemini(system: str, prompt: str, schema: dict) -> dict:
    body = json.dumps({
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema},
    }).encode()
    for attempt in range(2):
        try:
            return gemini_once(body)
        except RateLimited as e:
            if attempt:
                raise RuntimeError(str(e)) from None
            print("  gemini kena limit per menit, tunggu 60 s lalu coba lagi", flush=True)
            time.sleep(60)


class RateLimited(RuntimeError):
    pass


def gemini_once(body: bytes) -> dict:
    errors = []
    for model in dict.fromkeys(GEMINI_MODELS):
        req = urllib.request.Request(GEMINI_URL.format(model), data=body,
                                     headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"],
                                              "Content-Type": "application/json"})
        try:
            resp = json.load(urllib.request.urlopen(req, timeout=120))
        except urllib.error.HTTPError as e:
            errors.append(f"{model} HTTP {e.code}")
            if e.code in (404, 429, 500, 503):    # tidak ada / limit / sibuk: coba model berikutnya
                continue
            raise RuntimeError(f"Gemini {model} HTTP {e.code}: {e.read()[:300]!r}") from None
        except (TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            errors.append(f"{model} {type(e).__name__}")    # menggantung / koneksi putus
            continue
        print(f"  llm pakai {model}", flush=True)
        return parse_gemini(resp)
    msg = "semua model Gemini gagal: " + ", ".join(errors)
    if any("429" in e or "503" in e for e in errors):
        raise RateLimited(msg)
    raise RuntimeError(msg)


def parse_gemini(resp: dict) -> list[dict]:
    cands = resp.get("candidates") or []
    if not cands:
        raise RuntimeError(f"Gemini tidak menjawab: {resp.get('promptFeedback')}")
    if cands[0].get("finishReason") != "STOP":
        raise RuntimeError(f"jawaban Gemini berhenti: {cands[0].get('finishReason')}")
    text = "".join(p.get("text", "") for p in cands[0]["content"]["parts"] if not p.get("thought"))
    return json.loads(text)


ASK = {"claude": ask_claude, "gemini": ask_gemini}
DEAD: set[str] = set()


def ask_json(system: str, prompt: str, schema: dict, cache) -> tuple[dict | None, str]:
    """Coba provider berurutan, simpan jawaban di `cache`. Return (jawaban atau None, nama provider)."""
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")), "cache"
    for name in providers():
        if name in DEAD:
            continue
        try:
            answer = ASK[name](system, prompt, schema)
        except Exception as e:  # saldo habis, limit, jaringan: coba provider berikutnya
            msg = str(e)
            print(f"  {name} gagal: {msg[:160]}", flush=True)
            if any(k in msg.lower() for k in ("credit balance", "api key", "authentication", "permission")):
                DEAD.add(name)    # tidak akan berhasil selama proses ini, jangan dicoba lagi
            continue
        cache.write_text(json.dumps(answer, ensure_ascii=False, indent=2), encoding="utf-8")
        return answer, name
    return None, "heuristik"


RETITLE_SYSTEM = """You write the final titles for a batch of vertical short clips that will be posted on
the same YouTube channel. You see every clip's transcript at once.

Style: 3 to 9 words, at most 60 characters. TITLE_RULES

Hard rules:
- Every title in the batch must be different, and no two may share the same phrase or template.
- Improve flat draft titles; keep a draft only if it already has energy."""
RETITLE_SYSTEM = RETITLE_SYSTEM.replace("TITLE_RULES", TITLE_RULES)

RETITLE_SCHEMA = {
    "type": "object",
    "properties": {"titles": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "title": {"type": "string"}},
        "required": ["id", "title"], "additionalProperties": False}}},
    "required": ["titles"],
    "additionalProperties": False,
}


def retitle(video_id: str, clips: list[dict], context: str = "") -> list[dict]:
    """Satu panggilan untuk semua clip final supaya judul unik dan tidak menyalin contoh.
    clips: [{"title", "text", ...}]. Kalau LLM gagal, judul lama dipakai."""
    if len(clips) < 2:
        return clips
    blocks = [f"<clip id=\"{i}\" draft_title=\"{c.get('title', '')}\">\n{c.get('text', '')[:1200]}\n</clip>"
              for i, c in enumerate(clips)]
    prompt = (context + "\n\n" if context else "") + "\n\n".join(blocks) + "\n\nReturn one title per clip id."
    key = hashlib.sha1((RETITLE_SYSTEM + prompt).encode()).hexdigest()[:10]   # aturan berubah = jawab ulang
    answer, _ = ask_json(RETITLE_SYSTEM, prompt, RETITLE_SCHEMA, work_dir(video_id) / f"retitle_{key}.json")
    if not answer:
        return clips
    new = {a["id"]: proper_title(a["title"]) for a in answer["titles"] if isinstance(a.get("id"), int)}
    return [{**c, "title": new.get(i) or c.get("title", "")} for i, c in enumerate(clips)]


def apply_llm(video_id: str, cands: list[dict], answers: list[dict]) -> list[dict]:
    out = []
    for a in answers:
        i = a.get("id")
        if not isinstance(i, int) or not 0 <= i < len(cands) or not a.get("keep"):
            continue
        c = cands[i]
        segs = c["segments"]
        lo, hi = segs[0]["start"], segs[-1]["end"]
        start = float(np.clip(a["start"], lo, hi))
        end = float(np.clip(a["end"], start + 1, hi))
        start, end = snap_to_words(segs, start, end)
        punch = float(a["punchline"]) if start <= a["punchline"] <= end else loud_peak(video_id, start, end)
        start, end = clamp_len(start, end, punch)
        out.append({**c, "start": round(start, 2), "end": round(end, 2), "punchline": round(punch, 2),
                    "title": proper_title(a["title"]), "reason": a["reason"], "llm_score": a["score"],
                    "note": (a.get("context") or "").strip(), "hashtags": clean_tags(a.get("hashtags"))})
    return sorted(out, key=lambda c: (-c["llm_score"], -c["score"]))


def drop_overlaps(clips: list[dict], max_overlap: float = 0.3) -> list[dict]:
    """Clip sudah urut terbaik dulu. Buang yang sebagian besar isinya sama dengan clip yang lebih baik."""
    kept = []
    for c in clips:
        dur = c["end"] - c["start"]
        if all(min(c["end"], k["end"]) - max(c["start"], k["start"]) <= max_overlap * dur for k in kept):
            kept.append(c)
    return kept


# ---------- mode manual: tanpa API key, prompt disalin ke ChatGPT/Gemini lalu jawabannya ditempel ----------

MANUAL_MAX = 15     # kandidat per prompt manual: cukup pendek untuk chat gratis


def manual_prompt(cands: list[dict], context: str = "") -> str:
    """Satu teks utuh untuk ditempel ke chat AI: instruksi, kandidat, dan format jawaban."""
    example = {"clips": [{"id": 0, "keep": True, "score": 8, "start": 1234.5, "end": 1258.0, "punchline": 1251.2,
                          "title": "He was NOT ready for that 💀", "reason": "...", "context": "",
                          "hashtags": ["streamername", "gamename", "funny"]}]}
    return (SYSTEM + "\n\n" + (context + "\n\n" if context else "") + build_prompt(cands[:MANUAL_MAX])
            + "\n\nAnswer with ONLY one JSON object, no other text, in exactly this shape "
              "(one entry per candidate id, keep=false for rejected ones):\n"
            + json.dumps(example, ensure_ascii=False))


def parse_manual(text: str, n_cands: int) -> list[dict]:
    """Ambil JSON dari jawaban yang ditempel (boleh dibungkus ```json ... ``` atau ada teks lain).
    ValueError dengan pesan yang jelas kalau jawabannya tidak bisa dipakai."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Jawaban kosong. Tempel seluruh jawaban dari ChatGPT/Gemini.")
    a, b = text.find("{"), text.rfind("}")
    if a < 0:
        raise ValueError("Tidak ada JSON di jawaban. Minta AI-nya menjawab dalam format JSON saja.")
    if b <= a:
        raise ValueError("JSON-nya terpotong. Salin ulang jawabannya sampai akhir.")
    try:
        data = json.loads(text[a:b + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON-nya rusak atau terpotong ({e.msg}). Salin ulang jawabannya sampai akhir.") from None
    clips = data.get("clips") if isinstance(data, dict) else None
    if not isinstance(clips, list) or not clips:
        raise ValueError("JSON tidak berisi daftar \"clips\".")
    need = ("id", "keep", "start", "end")
    good = []
    for c in clips:
        if not isinstance(c, dict) or any(k not in c for k in need):
            continue
        if not isinstance(c["id"], int) or not 0 <= c["id"] < n_cands:
            continue
        try:
            start, end = float(c["start"]), float(c["end"])
        except (TypeError, ValueError):
            continue
        punch = c.get("punchline")
        good.append({"id": c["id"], "keep": bool(c["keep"]), "score": int(c.get("score") or 5),
                     "start": start, "end": end,
                     "punchline": float(punch) if isinstance(punch, (int, float)) else (start + end) / 2,
                     "title": proper_title(str(c.get("title") or "")), "reason": str(c.get("reason") or "pilihan manual"),
                     "context": str(c.get("context") or ""), "hashtags": clean_tags(c.get("hashtags"))})
    if not good:
        raise ValueError("Tidak ada clip yang bisa dipakai: setiap clip butuh id, keep, start, dan end.")
    if not any(c["keep"] for c in good):
        raise ValueError("Semua kandidat ditolak (keep=false). Coba video lain atau minta AI lebih longgar.")
    return good


def refine_manual(video_id: str, cands: list[dict], text: str) -> list[dict]:
    """Terapkan jawaban manual ke kandidat yang sama dengan prompt-nya."""
    cands = cands[:MANUAL_MAX]
    return drop_overlaps(apply_llm(video_id, cands, parse_manual(text, len(cands))))


BATCH = 25     # kandidat per request; jawaban JSON untuk puluhan kandidat bisa terpotong


def refine(video_id: str, cands: list[dict], context: str = "") -> tuple[list[dict], str]:
    """cands: [{"t", "score", "segments"}]. Return (clip terurut terbaik dulu, mode yang dipakai).
    context: info video (judul, channel) supaya LLM paham konteksnya.
    Kandidat banyak dinilai per kelompok BATCH, lalu semua hasil diurutkan bersama."""
    if not cands:
        return [], "kosong"
    out, modes = [], set()
    for i in range(0, len(cands), BATCH):
        part = cands[i:i + BATCH]
        prompt = (context + "\n\n" if context else "") + build_prompt(part)
        key = hashlib.sha1((SYSTEM + prompt).encode()).hexdigest()[:10]       # aturan berubah = jawab ulang
        answer, name = ask_json(SYSTEM, prompt, SCHEMA, work_dir(video_id) / f"refine_{key}.json")
        if answer is None:
            out += heuristic(video_id, part)
            modes.add("heuristik")
        else:
            out += apply_llm(video_id, part, answer["clips"])
            modes.add("llm" if name == "cache" else name)
    out.sort(key=lambda c: (-(c["llm_score"] if c["llm_score"] is not None else -1), -c["score"]))
    return drop_overlaps(out), "+".join(sorted(modes))


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        print("usage: python -m src.refine <video_id>")
        sys.exit(1)
    vid = argv[1]
    cands = []
    for p in sorted(work_dir(vid).glob("transcript_*_60.json")):
        t = int(p.stem.split("_")[1])
        cands.append({"t": t, "score": 0.0, "segments": json.loads(p.read_text(encoding="utf-8"))})
    clips, mode = refine(vid, cands)
    print(f"mode: {mode}, {len(clips)} dari {len(cands)} kandidat dipakai")
    for c in clips:
        n = len(words_in(c["segments"], c["start"], c["end"]))
        print(f"  {c['start']:.1f}-{c['end']:.1f} ({c['end'] - c['start']:.0f}s, {n} kata) "
              f"punch {c['punchline']:.1f} skor {c['llm_score']} {c['title']!r} | {c['reason']}")


if __name__ == "__main__":
    main(sys.argv)
