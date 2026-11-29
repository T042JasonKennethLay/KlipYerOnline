"""Video dengan dua orang: podcast berdua atau dua facecam di stream game.

Dua layout:
  duo     : layar dibagi. Podcast (wajah besar): orang kiri di atas, orang kanan di bawah, masing-masing
            1080x960. Dua facecam kecil: dua panel kamera berdampingan di atas, gameplay di bawah.
  speaker : crop 9:16 yang pindah ke orang yang sedang bicara (cut keras, seperti editan podcast).
            Pembicara dicari dari gerakan mulut (landmark YuNet) selama ada kata di transkrip.

Semua waktu relatif ke awal clip (detik), posisi x dalam 0..1 lebar frame sumber.

    python -m src.duo <video.mp4>        # tampilkan wajah yang ditemukan dan kotak layout duo
"""
import subprocess
import sys
from pathlib import Path

import numpy as np

from src.reframe import detect_faces, ensure_yunet

MIN_SIZE_RATIO = 0.5     # wajah kedua minimal setengah tinggi wajah terbesar
PODCAST_FACE = 0.13     # tinggi wajah > 13% tinggi frame = podcast/IRL; lebih kecil = facecam di stream
STACK_ASPECT = 1080 / 960
CAM_PANEL_ASPECT = 540 / 640
STACK_EXPAND, STACK_TOP = 3.0, 0.9      # panel podcast: kepala sampai dada, ruang di atas kepala
CAM_EXPAND, CAM_TOP = 2.2, 0.6          # panel facecam: wajah besar dan jelas

SPEAKER_FPS = 10         # sampel per detik untuk membaca gerakan mulut
SPEAKER_W = 640          # lebar frame untuk deteksi (ringan, wajah podcast tetap cukup besar)
MIN_SHOT = 1.5           # detik minimal sebelum kamera boleh pindah lagi
SMOOTH = 1.0             # detik penghalusan skor gerak mulut
SWITCH_RATIO = 1.5       # orang lain harus jelas lebih aktif sebelum kamera pindah
LEAD = 0.15              # pindah sesaat sebelum orang berikutnya mulai bicara
SPLIT_GAP = 0.15         # dua orang = dua kelompok posisi x yang terpisah minimal 15% lebar frame


def center(f) -> tuple[float, float]:
    return f[0] + f[2] / 2, f[1] + f[3] / 2


def face_clusters(frames: list[list[np.ndarray]], min_hit: float = 0.5) -> list[np.ndarray]:
    """Wajah yang muncul di tempat yang sama di banyak frame (maksimal 2, urut kiri ke kanan).
    Sama seperti src.reframe.stable_face, tapi tiap kelompok diambil sekali dan tidak boleh tumpang tindih."""
    n = max(len(frames), 1)
    groups: list[list[np.ndarray]] = []
    for cand in (f for fr in frames for f in fr):
        cx, cy = center(cand)
        if any(abs(cx - center(np.median(g, axis=0))[0]) < cand[2] for g in groups):
            continue                                        # orang ini sudah punya kelompok
        hits = []
        for fr in frames:
            near = [f for f in fr if abs(center(f)[0] - cx) < cand[2] * 0.5 and abs(center(f)[1] - cy) < cand[3] * 0.5
                    and 0.6 < f[3] / cand[3] < 1.6]
            if near:
                hits.append(min(near, key=lambda f: abs(center(f)[0] - cx) + abs(center(f)[1] - cy)))
        if len(hits) >= n * min_hit:
            groups.append(hits)
    faces = [np.median(g, axis=0) for g in sorted(groups, key=len, reverse=True)]
    if faces:   # dua orang di satu shot (atau dua facecam) ukurannya mirip; wajah kecil = poster/foto di dinding
        big = max(f[3] for f in faces)
        faces = [f for f in faces if f[3] >= big * MIN_SIZE_RATIO]
    return sorted(faces[:2], key=lambda f: center(f)[0])


def panel_box(face, W: int, H: int, aspect: float, expand: float, top: float) -> tuple[int, int, int, int]:
    """Kotak crop (x, y, w, h) dengan rasio panel, wajah di tengah horizontal, ruang di atas kepala."""
    x, y, w, h = face
    ch = min(h * expand, H)
    cw = min(ch * aspect, W)
    ch = cw / aspect
    x0 = int(np.clip(x + w / 2 - cw / 2, 0, W - cw))
    y0 = int(np.clip(y - top * h, 0, H - ch))
    return x0 // 2 * 2, y0 // 2 * 2, int(cw) // 2 * 2, int(ch) // 2 * 2


def duo_layout(video: Path) -> dict | None:
    """{"mode": "stack"|"cams", "boxes": [kotak kiri, kotak kanan]} atau None kalau bukan dua orang."""
    frames, W, H = detect_faces(video)
    faces = face_clusters(frames)
    if len(faces) < 2:
        return None
    if max(f[3] for f in faces) > H * PODCAST_FACE:
        boxes = [panel_box(f, W, H, STACK_ASPECT, STACK_EXPAND, STACK_TOP) for f in faces]
        return {"mode": "stack", "boxes": boxes}
    boxes = [panel_box(f, W, H, CAM_PANEL_ASPECT, CAM_EXPAND, CAM_TOP) for f in faces]
    return {"mode": "cams", "boxes": boxes, "game_x": game_x(faces, W, H)}


def game_x(faces, W: int, H: int) -> int:
    """Posisi x potongan gameplay (setinggi frame) yang paling sedikit menabrak dua facecam.
    Bingkai facecam ditaksir dari wajahnya: sekitar 4x lebar wajah, dari atas sampai 2,6x tinggi wajah."""
    from src.render import GAME_H, W as OUT_W

    gw = int(H * OUT_W / GAME_H) // 2 * 2
    cams = [(f[0] - 1.5 * f[2], f[0] + 2.5 * f[2], f[1] + 2.6 * f[3]) for f in faces]

    def hit(x):
        return sum(max(0.0, min(x + gw, b) - max(x, a)) * bottom for a, b, bottom in cams)

    xs = range(0, max(W - gw, 0) + 1, 4)
    best = min(xs, key=lambda x: (round(hit(x)), abs(x + gw / 2 - W / 2)))
    return best // 2 * 2


# ---------- speaker: kamera ikut yang bicara ----------

def mouth_samples(input_args: list[str], src_w: int, src_h: int, dur: float):
    """Baca clip sekali (10 fps, lebar 640). Return (daftar [(t, [(cx, gerak mulut)])], lebar, tinggi).
    Gerak mulut = beda piksel area mulut dengan frame sebelumnya, dikurangi gerak area mata
    (kepala yang bergerak menggerakkan keduanya, bicara hanya mulut)."""
    import cv2

    w = SPEAKER_W
    h = int(round(src_h * w / src_w / 2)) * 2
    cmd = ["ffmpeg", "-v", "error", *input_args, "-t", f"{dur:.3f}", "-an",
           "-vf", f"fps={SPEAKER_FPS},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    det = cv2.FaceDetectorYN.create(str(ensure_yunet()), "", (w, h), score_threshold=0.6)
    size = w * h * 3
    out, prev, i = [], [], 0

    def patch(gray, x0, y0, x1, y1):
        x0, y0 = max(int(x0), 0), max(int(y0), 0)
        x1, y1 = min(int(x1), w), min(int(y1), h)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return None
        return cv2.resize(gray[y0:y1, x0:x1], (32, 16), interpolation=cv2.INTER_AREA).astype(np.float32)

    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            _, faces = det.detect(frame)
            cur = []
            for f in faces if faces is not None else []:
                fx, fy, fw, fh = f[:4]
                (rex, rey), (lex, ley), (rmx, rmy), (lmx, lmy) = f[4:6], f[6:8], f[10:12], f[12:14]
                my = (rmy + lmy) / 2
                mouth = patch(gray, rmx - 0.15 * fw, my - 0.15 * fh, lmx + 0.15 * fw, my + 0.25 * fh)
                eyes = patch(gray, rex - 0.15 * fw, min(rey, ley) - 0.12 * fh, lex + 0.15 * fw, max(rey, ley) + 0.12 * fh)
                cur.append({"cx": (fx + fw / 2) / w, "fw": fw / w, "mouth": mouth, "eyes": eyes})
            moves = []
            for c in cur:
                p = min(prev, key=lambda q: abs(q["cx"] - c["cx"]), default=None)
                move = 0.0
                if (p is not None and abs(p["cx"] - c["cx"]) < c["fw"] and c["mouth"] is not None
                        and p["mouth"] is not None and c["eyes"] is not None and p["eyes"] is not None):
                    m = float(np.abs(c["mouth"] - p["mouth"]).mean())
                    e = float(np.abs(c["eyes"] - p["eyes"]).mean())
                    move = max(m - e, 0.0)
                moves.append((c["cx"], move))
            out.append((i / SPEAKER_FPS, moves))
            prev = cur
            i += 1
    return out


def split_people(samples) -> list[float] | None:
    """Posisi x dua orang (kiri, kanan) dari semua wajah yang terlihat, atau None kalau cuma satu orang."""
    xs = sorted(cx for _, faces in samples for cx, _ in faces)
    if len(xs) < 10:
        return None
    gaps = np.diff(xs)
    k = int(np.argmax(gaps))
    if gaps[k] < SPLIT_GAP:
        return None
    left, right = xs[:k + 1], xs[k + 1:]
    if min(len(left), len(right)) < len(xs) * 0.15:      # kelompok kecil: wajah nyasar, bukan orang kedua
        return None
    return [float(np.median(left)), float(np.median(right))]


def speaker_shots(samples, people: list[float], speech: list[tuple[float, float]]) -> list[tuple[float, int]]:
    """[(waktu mulai, orang 0/1)]: siapa yang dipotret di tiap bagian clip."""
    t = np.array([s[0] for s in samples])
    act = np.zeros((len(samples), 2))
    for i, (_, faces) in enumerate(samples):
        for cx, move in faces:
            k = int(np.argmin([abs(cx - p) for p in people]))
            act[i, k] = max(act[i, k], move)
    talking = np.zeros(len(samples), bool)
    for a, b in speech:
        talking |= (t >= a) & (t < b)
    # skor per orang dihaluskan SMOOTH detik supaya tawa atau gerakan sesaat tidak memindah kamera
    win = max(int(SMOOTH * SPEAKER_FPS), 1)
    kernel = np.ones(win) / win
    sm = np.stack([np.convolve(act[:, k], kernel, mode="same") for k in range(2)], axis=1)
    first = talking & (t < (t[talking][0] if talking.any() else 0) + 2.0)    # siapa yang bicara di awal
    who = 0 if sm[first, 0].sum() >= sm[first, 1].sum() else 1
    shots = [(0.0, who)]
    for i in range(len(samples)):
        if not talking[i]:
            continue
        other = 1 - who
        if sm[i, other] > sm[i, who] * SWITCH_RATIO + 0.5 and t[i] - shots[-1][0] >= MIN_SHOT:
            who = other
            shots.append((max(float(t[i]) - LEAD, shots[-1][0] + MIN_SHOT), who))
    return shots


def crop_center(people: list[float], k: int, src_w: int, src_h: int) -> float:
    """Pusat crop 9:16 untuk orang k. Kalau keduanya muat dalam satu crop, ambil tengah-tengah keduanya."""
    cw = src_h * 9 / 16 / src_w
    if people[1] - people[0] < cw * 0.7:
        return (people[0] + people[1]) / 2
    return people[k]


def speaker_track(input_args: list[str], src_w: int, src_h: int, dur: float,
                  speech: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
    """Shot [(t mulai, pusat-x 0..1)] yang pindah antar pembicara, atau None kalau hanya satu orang.
    speech: [(mulai, selesai)] kata-kata di clip, relatif ke awal clip. Ubah jadi titik kunci crop
    dengan hard_keys (setelah waktunya dipetakan ke timeline jump cut)."""
    samples = mouth_samples(input_args, src_w, src_h, dur)
    people = split_people(samples)
    if not people:
        return None
    return [(t, crop_center(people, k, src_w, src_h)) for t, k in speaker_shots(samples, people, speech)]


def hard_keys(shots: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Titik kunci untuk src.render.track_expr yang berpindah seketika (cut), bukan bergeser pelan."""
    keys: list[tuple[float, float]] = []
    for t, x in shots:
        if keys and abs(x - keys[-1][1]) < 1e-3:
            continue
        if keys:
            keys.append((round(t - 0.001, 3), keys[-1][1]))    # tahan posisi lama sampai titik potong
        keys.append((round(t, 3), x))
    return keys


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        print(__doc__)
        sys.exit(1)
    video = Path(argv[1])
    frames, W, H = detect_faces(video)
    faces = face_clusters(frames)
    print(f"{W}x{H}, {len(faces)} wajah stabil: {[[int(v) for v in f] for f in faces]}")
    print("duo:", duo_layout(video))


if __name__ == "__main__":
    main(sys.argv)
