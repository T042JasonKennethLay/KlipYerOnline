"""Caption gaya clipper.

Gaya (STYLES):
    karaoke   3 kata per layar, kata yang sedang diucapkan berwarna sorot (default)
    pop       satu kata besar per layar dengan pop, kata baru selalu berwarna sorot
    standard  kalimat pendek putih (sampai 6 kata), tanpa highlight
    sorot     1-2 baris; bagian yang sedang diucapkan berwarna sorot dan lebih besar, sisanya putih kecil
    none      tanpa caption (judul tetap tampil)

Tampilan teks (Look) bisa diatur untuk semua gaya: font (file .ttf/.otf di folder fonts/), warna sorot,
ukuran, animasi masuk (miring lalu lurus, seperti clip referensi), dan huruf kapital.

Semua gaya memakai aturan anti-overlap: akhir kata tidak boleh melewati awal kata berikutnya,
supaya timestamp whisper yang beririsan tidak memunculkan teks dobel.

    python -m src.captions --fonts      # daftar font yang bisa dipakai (JSON)
"""
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"
FONT = "Montserrat ExtraBold"
DEFAULT_COLOR = "#FFC31F"
SIZES = {"kecil": 0.85, "sedang": 1.0, "besar": 1.18}

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Clip,{font},{clip},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,5,60,60,0,1
Style: Pop,{font},{pop},&H00{hl},&H00{hl},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,9,4,5,60,60,0,1
Style: Sorot,{font},{sorot},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,4,5,70,70,0,1
Style: Line,{font},{line},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,5,90,90,0,1
Style: Note,{FONT},44,&H00FFFFFF,&H00FFFFFF,&H40000000,&H00000000,-1,0,0,0,100,100,0,0,3,12,0,8,110,110,0,1
Style: Title,{FONT},62,&H00000000,&H00000000,&H00FFFFFF,&H00000000,-1,0,0,0,100,100,0,0,3,14,0,8,90,90,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

WHITE = "&HFFFFFF&"
MAX_GAP = 1.0             # jeda lebih dari ini = chunk caption baru
TITLE_SECS = 3.0          # judul tampil di awal clip, lalu hilang supaya tidak menutupi wajah
NOTE_SECS = 4.0           # catatan konteks ("setelah kalah 5x...") sedikit lebih lama, perlu dibaca
STYLES = ("karaoke", "pop", "standard", "sorot", "none")
HOLD = 0.35               # kata/kalimat terakhir sebelum jeda ditahan sebentar supaya sempat terbaca
LINE_WORDS, LINE_CHARS = 6, 30
TILT, TILT_MS = 5, 200    # animasi masuk: miring 5 derajat lalu lurus dalam 0,2 detik


@dataclass
class Look:
    font: str = FONT
    color: str = DEFAULT_COLOR       # warna sorot, #RRGGBB
    size: str = "sedang"             # kunci SIZES
    motion: bool = True              # animasi masuk
    upper: bool = True               # huruf kapital

    @classmethod
    def from_dict(cls, d: dict | None) -> "Look":
        """Dari opsi CLI/aplikasi; nilai yang tidak valid diganti bawaan."""
        d = d or {}
        look = cls()
        if d.get("font") and d["font"] in {f["family"] for f in list_fonts()}:
            look.font = d["font"]
        if re.fullmatch(r"#[0-9A-Fa-f]{6}", str(d.get("color", ""))):
            look.color = d["color"].upper()
        if d.get("size") in SIZES:
            look.size = d["size"]
        if "motion" in d:
            look.motion = bool(d["motion"])
        if "upper" in d:
            look.upper = bool(d["upper"])
        return look

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def hl(self) -> str:
        """Warna sorot dalam urutan ASS (BGR), tanpa &H."""
        r, g, b = self.color[1:3], self.color[3:5], self.color[5:7]
        return f"{b}{g}{r}".upper()

    def header(self) -> str:
        k = SIZES.get(self.size, 1.0)
        return HEADER.format(font=self.font, FONT=FONT, hl=self.hl, clip=round(84 * k), pop=round(118 * k),
                             sorot=round(76 * k), line=round(68 * k))

    def enter(self, pos: tuple[int, int]) -> str:
        """Tag animasi masuk grup baru (kosong kalau animasi dimatikan)."""
        if not self.motion:
            return ""
        return f"\\org({pos[0]},{pos[1]})\\frz{TILT}\\t(0,{TILT_MS},\\frz0)"


EMOJI = re.compile("[🀀-🫿☀-➿️‍]")


def no_emoji(text: str) -> str:
    """Buang emoji (libass hanya bisa hitam putih) dan rapikan spasinya."""
    return " ".join(EMOJI.sub("", text).split())


def font_family(path: Path) -> str | None:
    """Nama family font (yang dicari libass), dibaca dari tabel name."""
    try:
        from fontTools.ttLib import TTFont
        names = TTFont(path, lazy=True, fontNumber=0)["name"]
        full = names.getDebugName(4)          # full name, misal "Montserrat ExtraBold"
        return full or names.getDebugName(1)
    except Exception:
        return None


def list_fonts() -> list[dict]:
    out = []
    for p in sorted(FONTS_DIR.glob("*")):
        if p.suffix.lower() in (".ttf", ".otf"):
            fam = font_family(p)
            if fam:
                out.append({"family": fam, "file": p.name})
    return out


def ass_time(t: float) -> str:
    cs = int(round(max(t, 0) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def clean(word: str, upper: bool = True) -> str:
    w = re.sub(r"[{}\\]", "", word).strip()
    w = w.upper() if upper else w
    return w.strip(",.?!") if len(w) > 1 else w


def chunk_words(words: list[dict], size: int) -> list[list[dict]]:
    """Pecah per `size` kata, tapi mulai chunk baru kalau ada jeda panjang."""
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) == size or w["start"] - cur[-1]["end"] > MAX_GAP):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def title_event(title: str, y: int) -> str:
    """Judul hitam di kotak putih (gaya clipper), muncul dengan pop lalu fade out."""
    txt = re.sub(r"[{}\\]", "", title).strip()     # kapitalisasi asli: gaya judul Gen Z sering huruf kecil
    tags = f"{{\\an8\\q0\\pos(540,{y})\\fscx90\\fscy90\\t(0,120,\\fscx100\\fscy100)\\fad(0,250)}}"
    return f"Dialogue: 1,{ass_time(0)},{ass_time(TITLE_SECS)},Title,,0,0,0,,{tags}{txt}"


def note_event(note: str, y: int) -> str:
    """Catatan konteks: teks putih di kotak gelap transparan, di bawah judul."""
    txt = re.sub(r"[{}\\]", "", note).strip()
    tags = f"{{\\an8\\q0\\pos(540,{y})\\fad(150,250)}}"
    return f"Dialogue: 1,{ass_time(0.2)},{ass_time(NOTE_SECS)},Note,,0,0,0,,{tags}{txt}"


def no_overlap(words: list[dict]) -> list[dict]:
    """Urutkan dan rapikan: start naik terus, end_i <= start_{i+1}, durasi minimal 1 frame."""
    out = []
    for w in sorted(words, key=lambda w: w["start"]):
        w = dict(w)
        if out and w["start"] < out[-1]["start"] + 0.04:
            w["start"] = out[-1]["start"] + 0.04
        w["end"] = max(w["end"], w["start"] + 0.04)
        if out:
            out[-1]["end"] = min(out[-1]["end"], w["start"])
        out.append(w)
    return out


def held_end(words: list[dict], i: int, clip_end: float) -> float:
    """Akhir tampil kata ke-i: sampai kata berikutnya mulai, atau ditahan HOLD detik kalau ada jeda."""
    nxt = words[i + 1]["start"] if i + 1 < len(words) else clip_end
    return min(max(words[i]["end"], min(words[i]["end"] + HOLD, nxt)), nxt, clip_end)


def karaoke_events(words: list[dict], clip_start: float, clip_end: float, pos: tuple[int, int],
                   look: Look, chunk: int = 3) -> list[str]:
    events = []
    for group in chunk_words(words, chunk):
        for j, w in enumerate(group):
            st = max(w["start"], clip_start) - clip_start
            nxt = group[j + 1]["start"] if j + 1 < len(group) else w["end"]
            en = min(nxt, clip_end) - clip_start
            if en <= st:
                continue
            parts = []
            for k, g in enumerate(group):
                txt = clean(g["word"], look.upper)
                parts.append(f"{{\\c&H{look.hl}&}}{txt}{{\\c{WHITE}}}" if k == j else txt)
            anim = ("\\fscx112\\fscy112\\t(0,90,\\fscx100\\fscy100)" + look.enter(pos)) if j == 0 and look.motion else ""
            tags = f"{{\\an5\\pos({pos[0]},{pos[1]}){anim}}}"
            events.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Clip,,0,0,0,,{tags}{' '.join(parts)}")
    return events


def pop_events(words: list[dict], clip_start: float, clip_end: float, pos: tuple[int, int], look: Look) -> list[str]:
    events = []
    for i, w in enumerate(words):
        st, en = max(w["start"], clip_start) - clip_start, held_end(words, i, clip_end) - clip_start
        if en <= st:
            continue
        anim = "\\fscx70\\fscy70\\t(0,80,\\fscx108\\fscy108)\\t(80,140,\\fscx100\\fscy100)" if look.motion else ""
        tags = f"{{\\an5\\pos({pos[0]},{pos[1]}){anim}}}"
        events.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Pop,,0,0,0,,{tags}{clean(w['word'], look.upper)}")
    return events


def line_groups(words: list[dict]) -> list[list[dict]]:
    """Kalimat pendek: putus di jeda, tanda baca akhir, atau kalau sudah terlalu panjang."""
    groups, cur = [], []
    for w in words:
        too_long = len(cur) >= LINE_WORDS or len(" ".join(clean(x["word"]) for x in cur + [w])) > LINE_CHARS
        if cur and (too_long or w["start"] - cur[-1]["end"] > MAX_GAP):
            groups.append(cur)
            cur = []
        cur.append(w)
        if w["word"].strip()[-1:] in ".?!":
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def line_events(words: list[dict], clip_start: float, clip_end: float, pos: tuple[int, int], look: Look) -> list[str]:
    events, idx = [], 0
    for g in line_groups(words):
        idx += len(g)
        st = max(g[0]["start"], clip_start) - clip_start
        en = held_end(words, idx - 1, clip_end) - clip_start
        if en <= st:
            continue
        txt = " ".join(clean(w["word"], look.upper) for w in g)
        tags = f"{{\\an5\\pos({pos[0]},{pos[1]})\\fad(60,0)}}"
        events.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Line,,0,0,0,,{tags}{txt}")
    return events


SOROT_DIM = 78               # skala (%) kata yang tidak sedang diucapkan
SOROT_LINE_WORDS, SOROT_LINE_CHARS = 3, 16


def sorot_groups(words: list[dict]) -> list[list[list[dict]]]:
    """Kelompok tampil berisi 1-2 baris. Baris putus di koma, kalau sudah 3 kata atau 16 huruf;
    kelompok putus di jeda panjang atau akhir kalimat."""
    groups, lines, cur = [], [], []

    def close_line():
        nonlocal cur
        if cur:
            lines.append(cur)
            cur = []

    def close_group():
        nonlocal lines
        close_line()
        if lines:
            groups.append(lines)
            lines = []

    prev = None
    for w in words:
        if prev and w["start"] - prev["end"] > MAX_GAP:
            close_group()
        text = " ".join(clean(x["word"]) for x in cur + [w])
        if cur and (len(cur) >= SOROT_LINE_WORDS or len(text) > SOROT_LINE_CHARS):
            close_line()
            if len(lines) == 2:
                close_group()
        cur.append(w)
        tail = w["word"].strip()[-1:]
        if tail in ".?!":
            close_group()
        elif tail == ",":
            close_line()
            if len(lines) == 2:
                close_group()
        prev = w
    close_group()
    return groups


def sorot_events(words: list[dict], clip_start: float, clip_end: float, pos: tuple[int, int], look: Look) -> list[str]:
    """Satu kelompok tetap di layar; yang disorot pindah. Kelompok satu baris disorot per kata,
    kelompok dua baris per baris (seperti clip referensi). Kelompok baru masuk miring lalu lurus."""
    events, done = [], 0
    for lines in sorot_groups(words):
        flat = [w for ln in lines for w in ln]
        units = [[w] for w in flat] if len(lines) == 1 else lines
        last_idx = done + len(flat) - 1
        done += len(flat)
        for u, unit in enumerate(units):
            st = max(unit[0]["start"], clip_start) - clip_start
            en = (units[u + 1][0]["start"] if u + 1 < len(units) else held_end(words, last_idx, clip_end)) - clip_start
            en = min(en, clip_end - clip_start)
            if en <= st:
                continue
            active = {id(w) for w in unit}
            rows = []
            for ln in lines:
                parts = []
                for w in ln:
                    txt = clean(w["word"], look.upper)
                    if id(w) in active:
                        parts.append(f"{{\\c&H{look.hl}&\\fscx100\\fscy100}}{txt}")
                    else:
                        parts.append(f"{{\\c{WHITE}\\fscx{SOROT_DIM}\\fscy{SOROT_DIM}}}{txt}")
                rows.append(" ".join(parts))
            anim = look.enter(pos) if u == 0 else ""
            tags = f"{{\\an5\\pos({pos[0]},{pos[1]}){anim}}}"
            events.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Sorot,,0,0,0,,{tags}" + "\\N".join(rows))
    return events


def build_ass(words: list[dict], clip_start: float, clip_end: float, out_path: Path,
              chunk: int = 3, pos: tuple[int, int] = (540, 1180), title: str = "",
              title_y: int = 70, style: str = "karaoke", note: str = "", note_y: int | None = None,
              look: Look | dict | None = None) -> Path:
    """words: [{"word","start","end"}] dalam waktu absolut video. style: salah satu STYLES.
    note: catatan konteks singkat di awal clip (dari refine), note_y: posisinya (bawaan di bawah judul).
    look: tampilan teks (Look atau dict dari opsi), bawaan Montserrat kuning ukuran sedang."""
    look = look if isinstance(look, Look) else Look.from_dict(look)
    words = [w for w in words if w["end"] > clip_start and w["start"] < clip_end and clean(w["word"])]
    words = no_overlap(words)
    events = [title_event(title, title_y)] if title.strip() else []
    if note.strip():
        events.append(note_event(note, note_y if note_y is not None else title_y + 120))
    if style == "pop":
        events += pop_events(words, clip_start, clip_end, pos, look)
    elif style == "standard":
        events += line_events(words, clip_start, clip_end, pos, look)
    elif style == "sorot":
        events += sorot_events(words, clip_start, clip_end, pos, look)
    elif style != "none":
        events += karaoke_events(words, clip_start, clip_end, pos, look, chunk)
    out_path.write_text(look.header() + "\n".join(events) + "\n", encoding="utf-8")
    return out_path


if __name__ == "__main__":
    if "--fonts" in sys.argv:
        print(json.dumps({"fonts": list_fonts(), "default": Look().to_dict(), "sizes": list(SIZES)}))
    else:
        print(__doc__)
