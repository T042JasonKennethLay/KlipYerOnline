"""Cari posisi facecam di video 16:9 supaya bisa ditaruh di atas layout 9:16.

Urutan: preset per channel (paling stabil) → auto-detect wajah pakai YuNet → None (center crop).
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

import numpy as np

from src.paths import ROOT

PRESETS = ROOT / "presets"
YUNET = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
CAM_ASPECT = 1080 / 640


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def load_preset(channel: str):
    p = PRESETS / f"{slug(channel)}.json"
    if p.exists():
        return tuple(json.loads(p.read_text())["cam_box"])
    return None


def save_preset(channel: str, box: tuple[int, int, int, int], source: str) -> Path:
    PRESETS.mkdir(exist_ok=True)
    p = PRESETS / f"{slug(channel)}.json"
    p.write_text(json.dumps({"channel": channel, "cam_box": list(box), "source": source}, indent=2))
    return p


def ensure_yunet() -> Path:
    if not YUNET.exists():
        YUNET.parent.mkdir(exist_ok=True)
        urllib.request.urlretrieve(YUNET_URL, YUNET)
    return YUNET


def detect_faces(video: Path, samples: int = 30) -> tuple[list[list[np.ndarray]], int, int]:
    """Semua wajah per frame sampel: [[x, y, w, h], ...] untuk tiap frame yang terbaca."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    det = cv2.FaceDetectorYN.create(str(ensure_yunet()), "", (W, H), score_threshold=0.7)
    frames = []
    for i in np.linspace(0, max(n - 1, 0), samples).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, frame = cap.read()
        if not ok:
            continue
        _, faces = det.detect(frame)
        frames.append([f[:4] for f in faces] if faces is not None else [])
    cap.release()
    return frames, W, H


HEADROOM = 0.45       # ruang di atas kotak wajah (rambut, headphone), dalam tinggi wajah


CAM_EXPAND = 1.9     # tinggi kotak = 1,9x tinggi wajah: wajah besar dan jelas di panel
CAM_TOP = 0.6        # tepi atas kotak 0,6x tinggi wajah di atas dahi (rambut, headphone, sedikit gerak)


def cam_box_from_face(face: np.ndarray, W: int, H: int, expand: float = CAM_EXPAND, top: float = CAM_TOP,
                      top_limit: int | None = None) -> tuple[int, int, int, int]:
    """Kotak 1080:640 di sekitar wajah, diukur dari atas kepala (YuNet hanya menandai dahi sampai dagu).
    top_limit: tepi atas facecam di stream (lihat cam_top); kotak tidak naik melewatinya supaya overlay
    stream di atas kamera (angka follower, nama) tidak ikut masuk."""
    x, y, w, h = face
    cx = x + w / 2
    ch = min(h * expand, H)
    cw = min(ch * CAM_ASPECT, W)
    ch = cw / CAM_ASPECT
    y0 = y - top * h
    if top_limit is not None:
        y0 = max(y0, top_limit)
    x0 = int(np.clip(cx - cw / 2, 0, W - cw)) // 2 * 2
    y0 = int(np.clip(y0, 0, H - ch)) // 2 * 2
    return x0, y0, int(cw) // 2 * 2, int(ch) // 2 * 2


def cam_top(video: Path, face, samples: int = 15) -> int | None:
    """Baris tepi atas facecam: garis mendatar paling tajam di atas kepala pada frame MEDIAN
    (overlay stream diam, orangnya bergerak, jadi tepi yang bertahan di median adalah bingkai kamera).
    None kalau tidak ada tepi yang jelas (misalnya kamera layar penuh)."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    grays = []
    for i in np.linspace(0, max(n - 1, 0), samples).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, frame = cap.read()
        if ok:
            grays.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
    cap.release()
    if len(grays) < 3:
        return None
    med = np.median(np.stack(grays), axis=0).astype(np.float32)
    x, y, w, h = (int(v) for v in face)
    x0, x1 = max(x - w, 0), min(x + 2 * w, med.shape[1])
    lo, hi = max(int(y - 1.3 * h), 1), max(int(y - 0.15 * h), 2)
    if hi <= lo:
        return None
    diff = np.abs(np.diff(med[:, x0:x1], axis=0)).mean(axis=1)     # diff[r] = beda baris r dan r+1
    region = diff[lo:hi]
    r = int(np.argmax(region))
    if region[r] < max(18.0, 3 * float(np.median(region))):
        return None
    return lo + r + 3                                              # sedikit di bawah garis bingkai


def stable_face(video: Path, samples: int = 30, min_hit: float = 0.4):
    """Return (wajah median [x, y, w, h], W, H), atau (None, W, H) kalau tidak ada wajah yang konsisten.
    Facecam = wajah yang paling sering muncul di TEMPAT YANG SAMA, bukan wajah terbesar: di game seperti
    GTA, wajah karakter sering lebih besar dari facecam tapi posisinya berpindah-pindah."""
    frames, W, H = detect_faces(video, samples)

    def center(f):
        return f[0] + f[2] / 2, f[1] + f[3] / 2

    best: list = []
    for cand in (f for fr in frames for f in fr):
        cx, cy = center(cand)
        hits = []
        for fr in frames:
            near = [f for f in fr if abs(center(f)[0] - cx) < cand[2] * 0.5 and abs(center(f)[1] - cy) < cand[3] * 0.5
                    and 0.6 < f[3] / cand[3] < 1.6]
            if near:
                hits.append(min(near, key=lambda f: abs(center(f)[0] - cx) + abs(center(f)[1] - cy)))
        if len(hits) > len(best):
            best = hits
    if len(best) < samples * min_hit:
        return None, W, H
    return np.median(np.array(best), axis=0), W, H


def detect_facecam(video: Path, samples: int = 30, min_hit: float = 0.5):
    """Return (x, y, w, h) area facecam, atau None kalau tidak ada wajah yang konsisten."""
    face, W, H = stable_face(video, samples, min_hit)
    return None if face is None else cam_box_from_face(face, W, H, top_limit=cam_top(video, face))


def face_inside(face, box) -> bool:
    """Seluruh wajah plus ruang kepala di atasnya ada di dalam kotak. Cukup titik tengahnya saja tidak:
    preset dari layout lain bisa memotong kepala (wajah masuk separuh)."""
    fx, fy, fw, fh = face
    x, y, w, h = box
    return x <= fx and fx + fw <= x + w and y <= fy - HEADROOM * fh and fy + fh <= y + h


# ---------- face tracking dinamis (video tanpa facecam tetap: IRL, just chatting, podcast) ----------

TRACK_FPS = 2          # sampel per detik
TRACK_W = 640          # lebar frame untuk deteksi (cukup untuk wajah, jauh lebih ringan dari 1080p)
DEADBAND = 0.08        # geser kurang dari 8% lebar frame diabaikan (kamera tidak goyang)
EMA = 0.25             # penghalusan: makin kecil makin pelan kameranya
MAX_KEYS = 40          # titik kunci maksimal di ekspresi ffmpeg
MIN_HIT = 0.3          # minimal 30% sampel ada wajah, kalau tidak: bukan video wajah


def sample_faces(input_args: list[str], src_w: int, src_h: int, dur: float) -> list[tuple[float, float | None]]:
    """Baca clip SEKALI lewat ffmpeg (2 fps, lebar 640) lalu deteksi wajah per frame.
    Return [(t, pusat-x wajah 0..1 atau None)], t relatif ke awal clip."""
    import subprocess

    import cv2

    w = TRACK_W
    h = int(round(src_h * w / src_w / 2)) * 2
    cmd = ["ffmpeg", "-v", "error", *input_args, "-t", f"{dur:.3f}", "-an",
           "-vf", f"fps={TRACK_FPS},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    det = cv2.FaceDetectorYN.create(str(ensure_yunet()), "", (w, h), score_threshold=0.6)
    out, prev, i = [], None, 0
    size = w * h * 3
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            _, faces = det.detect(frame)
            cx = None
            if faces is not None and len(faces):
                def pick(f):        # wajah besar, tapi yang dekat posisi sebelumnya diutamakan (tidak loncat)
                    c = (f[0] + f[2] / 2) / w
                    near = 1.0 if prev is None or abs(c - prev) < 0.15 else 0.6
                    return f[2] * f[3] * near
                f = max(faces, key=pick)
                cx = prev = float((f[0] + f[2] / 2) / w)
            out.append((i / TRACK_FPS, cx))
            i += 1
    return out


def smooth_track(samples: list[tuple[float, float | None]]) -> list[tuple[float, float]] | None:
    """Isi sampel kosong dengan posisi terakhir, deadband supaya tidak goyang, lalu EMA."""
    if not samples or sum(c is not None for _, c in samples) < len(samples) * MIN_HIT:
        return None
    first = next(c for _, c in samples if c is not None)
    held, target, cur, out = first, first, first, []
    for t, c in samples:
        if c is not None:
            held = c
        if abs(held - target) > DEADBAND:
            target = held
        cur += EMA * (target - cur)
        out.append((t, cur))
    return out


def keyframes(track: list[tuple[float, float]], tol: float = 0.01) -> list[tuple[float, float]]:
    """Kurangi titik: simpan hanya yang tidak bisa ditebak dari garis lurus tetangganya (gaya RDP)."""
    if len(track) <= 2:
        return track

    def rdp(pts):
        (t0, x0), (t1, x1) = pts[0], pts[-1]
        best, idx = 0.0, 0
        for k in range(1, len(pts) - 1):
            t, x = pts[k]
            pred = x0 + (x1 - x0) * (t - t0) / (t1 - t0 or 1)
            if abs(x - pred) > best:
                best, idx = abs(x - pred), k
        if best <= tol:
            return [pts[0], pts[-1]]
        return rdp(pts[:idx + 1])[:-1] + rdp(pts[idx:])

    keys = rdp(track)
    while len(keys) > MAX_KEYS:
        tol *= 1.5
        keys = rdp(track)
    return keys


def track_face(input_args: list[str], src_w: int, src_h: int, dur: float) -> list[tuple[float, float]] | None:
    """Titik kunci (t, pusat-x 0..1) untuk crop yang mengikuti wajah, atau None (pakai crop tengah)."""
    smooth = smooth_track(sample_faces(input_args, src_w, src_h, dur))
    return keyframes(smooth) if smooth else None


def preset_or_detect(video: Path | None, channel: str):
    """Preset channel dipakai hanya kalau wajah di video ini memang ada di dalamnya.
    Satu streamer bisa punya beberapa layout (stream biasa vs video reaksi), jadi selalu dicek."""
    preset = load_preset(channel)
    if video is None:
        return (preset, "preset") if preset else (None, "none")
    face, W, H = stable_face(video)
    if face is None:
        return (preset, "preset") if preset else (None, "none")
    if preset and face_inside(face, preset):
        return preset, "preset"
    box = cam_box_from_face(face, W, H, top_limit=cam_top(video, face))
    # tidak ada preset, atau preset dari layout lama yang memotong wajah: simpan yang baru, supaya clip
    # yang wajahnya tidak terdeteksi (banyak gerak) jatuh ke kotak yang benar, bukan ke preset lama
    save_preset(channel, box, "auto")
    return box, "auto"


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        print("usage: python -m src.reframe <video.mp4> [channel]")
        sys.exit(1)
    video = Path(argv[1])
    if len(argv) > 2:
        box, src = preset_or_detect(video, argv[2])
    else:
        box, src = detect_facecam(video), "auto"
    print(f"facecam : {box} ({src})")


if __name__ == "__main__":
    main(sys.argv)
