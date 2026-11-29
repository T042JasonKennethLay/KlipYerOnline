import functools
import os
import subprocess
import sys
from pathlib import Path

from src.paths import ROOT

W, H = 1080, 1920
CAM_H = 640
GAME_H = H - CAM_H
FONTS = ROOT / "fonts"


@functools.cache
def video_encoder() -> list[str]:
    """Pakai NVENC (GPU NVIDIA) kalau ada, kalau tidak fallback ke libx264."""
    test = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.1",
            "-c:v", "h264_nvenc", "-f", "null", "-"]
    if subprocess.run(test, capture_output=True).returncode == 0:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def rel(path: Path, cwd: Path) -> str:
    """Path relatif dengan slash biasa. Filter ffmpeg rewel dengan 'D:\' di Windows."""
    return os.path.relpath(path, cwd).replace("\\", "/")


def game_crop_x(src_w: int, src_h: int, cam_box: tuple[int, int, int, int]) -> int:
    """Potongan gameplay di tengah, tapi digeser menjauhi facecam supaya kamera tidak dobel."""
    gw = int(src_h * W / GAME_H) // 2 * 2
    x = (src_w - gw) // 2
    cx, _, cw, _ = cam_box
    if cx + cw / 2 > src_w / 2:
        x = min(x, cx - gw)
    else:
        x = max(x, cx + cw)
    return max(0, min(x, src_w - gw)) // 2 * 2


def canvas_filter(src: str, zoom: float = 1.0) -> str:
    """Video 16:9 utuh di tengah kanvas 9:16, latarnya video yang sama di-blur dan digelapkan.
    Blur dikerjakan di 270x480 lalu diperbesar: hasilnya mirip, jauh lebih ringan dari boxblur 1080p.
    zoom > 1 memperbesar video depan (sisi kiri/kanan terpotong)."""
    fg_w = int(W * max(1.0, min(zoom, 2.0))) // 2 * 2
    crop = f",crop={W}:ih" if fg_w > W else ""
    return (f"{src}split=2[bg][fg];"
            f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            f"boxblur=12:2,eq=brightness=-0.12:saturation=1.15,scale={W}:{H},setsar=1[bgb];"
            f"[fg]scale={fg_w}:-2{crop},setsar=1[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2[stack]")


def canvas_box(src_size: tuple[int, int] | None, zoom: float = 1.0) -> tuple[int, int]:
    """(y atas, y bawah) video depan di kanvas, untuk menaruh judul dan caption di ruang kosong."""
    sw, sh = src_size or (1920, 1080)
    fg_w = W * max(1.0, min(zoom, 2.0))
    fh = int(fg_w * sh / sw)
    top = (H - fh) // 2
    return top, top + fh


def track_expr(keys: list[tuple[float, float]], src_size: tuple[int, int]) -> tuple[int, str]:
    """(lebar crop, ekspresi x(t) piksel) dari titik kunci (t, pusat-x 0..1). Linear di antara titik,
    tahan nilai pertama/terakhir di luar rentang. Dievaluasi ffmpeg per frame."""
    sw, sh = src_size
    cw = int(sh * 9 / 16) // 2 * 2
    pts = [(t, int(max(0, min(cx * sw - cw / 2, sw - cw)))) for t, cx in keys]
    expr = str(pts[-1][1])
    for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
        seg = f"{x0}+({x1 - x0})*(t-{t0:.3f})/{max(t1 - t0, 1e-3):.3f}" if x1 != x0 else str(x0)
        expr = f"if(lt(t,{t1:.3f}),{seg},{expr})"
    expr = f"if(lt(t,{pts[0][0]:.3f}),{pts[0][1]},{expr})"
    return cw, expr      # dipakai di dalam tanda kutip tunggal di filtergraph, jadi koma aman


def duo_filter(src: str, duo: dict, src_size: tuple[int, int]) -> str:
    """Dua orang. stack: kotak kiri di atas, kanan di bawah (1080x960 masing-masing).
    cams: dua panel facecam 540x640 berdampingan di atas, gameplay di bawah menjauhi keduanya."""
    (x1, y1, w1, h1), (x2, y2, w2, h2) = duo["boxes"]
    if duo["mode"] == "stack":
        half = H // 2
        return (f"{src}split=2[a][b];"
                f"[a]crop={w1}:{h1}:{x1}:{y1},scale={W}:{half}:flags=lanczos,setsar=1[p1];"
                f"[b]crop={w2}:{h2}:{x2}:{y2},scale={W}:{half}:flags=lanczos,setsar=1[p2];"
                f"[p1][p2]vstack=inputs=2[stack]")
    gx = duo.get("game_x", (src_size[0] - int(src_size[1] * W / GAME_H)) // 2)     # lihat src.duo.game_x
    pw = W // 2
    sharp = f"scale={pw}:{CAM_H}:flags=lanczos,unsharp=5:5:0.7:5:5:0,setsar=1"
    return (f"{src}split=3[a][b][c];"
            f"[a]crop={w1}:{h1}:{x1}:{y1},{sharp}[c1];"
            f"[b]crop={w2}:{h2}:{x2}:{y2},{sharp}[c2];"
            f"[c1][c2]hstack=inputs=2[cam];"
            f"[c]crop=ih*{W}/{GAME_H}:ih:{gx}:0,scale={W}:{GAME_H},setsar=1[game];"
            f"[cam][game]vstack=inputs=2[stack]")


def build_filter(ass: Path | None = None, cwd: Path | None = None,
                 cam_box: tuple[int, int, int, int] | None = None, src_size: tuple[int, int] | None = None,
                 zoom: str = "", pre: str = "", canvas: float | None = None,
                 track: list[tuple[float, float]] | None = None, duo: dict | None = None) -> str:
    """track: titik kunci (t, pusat-x 0..1) dalam timeline clip (sesudah jump cut) untuk crop yang
    mengikuti wajah; butuh src_size."""
    """zoom: potongan filter tambahan setelah layout dan sebelum caption (lihat src.fx.zoom_filter).
    pre: filter yang dipasang langsung di video sumber, misal jump cut (select + setpts).
    canvas: kalau diisi (faktor zoom video depan), pakai layout kanvas blur, bukan crop.
    duo: {"mode": "stack"|"cams", "boxes": [kotak kiri, kotak kanan]} dari src.duo.duo_layout."""
    fc = ""
    src = "[0:v]"
    if pre:
        fc, src = f"[0:v]{pre}[v0];", "[v0]"
    if duo and src_size:
        fc += duo_filter(src, duo, src_size)
    elif canvas:
        fc += canvas_filter(src, canvas)
    elif track and src_size:
        cw, expr = track_expr(track, src_size)
        fc += f"{src}crop=w={cw}:h=ih:x='{expr}':y=0,scale={W}:{H},setsar=1[stack]"
    elif cam_box and src_size:
        x, y, w, h = cam_box
        gx = game_crop_x(*src_size, cam_box)
        fc += (f"{src}split=2[a][b];"
              # facecam di stream kecil (sekitar 340x200) lalu diperbesar 3x: lanczos + sedikit tajam
              f"[a]crop={w}:{h}:{x}:{y},scale={W}:{CAM_H}:flags=lanczos,unsharp=5:5:0.7:5:5:0,setsar=1[cam];"
              f"[b]crop=ih*{W}/{GAME_H}:ih:{gx}:0,scale={W}:{GAME_H},setsar=1[game];"
              f"[cam][game]vstack=inputs=2[stack]")
    else:
        fc += f"{src}crop=ih*9/16:ih,scale={W}:{H},setsar=1[stack]"
    last = "stack"
    if zoom:
        fc += f";[stack]fps=30{zoom}[zoomed]"
        last = "zoomed"
    if ass:
        fc += f";[{last}]ass={rel(ass, cwd)}:fontsdir={rel(FONTS, cwd)}[out]"
    else:
        fc += f";[{last}]null[out]"
    return fc


def video_size(src: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(src)],
                         capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(",")[:2]
    return int(w), int(h)


def render_vertical(src, out: Path, ass: Path | None = None,
                    cam_box: tuple[int, int, int, int] | None = None,
                    start: float = 0.0, end: float | None = None, fx: dict | None = None,
                    keep: list[tuple[float, float]] | None = None, canvas: float | None = None,
                    track: list[tuple[float, float]] | None = None, duo: dict | None = None) -> Path:
    """src: file lokal (Path) atau StreamSource (link langsung, butuh start dan end).
    canvas: faktor zoom video depan untuk layout kanvas blur (None = crop biasa / facecam).
    track: titik kunci face tracking (t, pusat-x 0..1) dalam timeline clip SESUDAH jump cut.

    fx: {"punch": detik relatif atau None, "seed": int, "music": bool, "zoom": bool} untuk SFX, zoom, dan lagu.
        punch sudah dalam timeline setelah jump cut.
    keep: potongan yang disimpan [(a, b)] relatif ke awal clip (src.cuts). None = tanpa jump cut.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(src, Path):
        inputs, amap = ["-i", str(src.resolve())], "0:a?"
        size = video_size(src) if cam_box or track or duo else None
        cwd = (ass or src).resolve().parent
    else:
        inputs, amap = src.input_args(start, end - start), src.audio_label
        size = (src.width, src.height)
        cwd = (ass or out).resolve().parent
    zoom = ""
    if fx:
        from src.fx import audio_plan, zoom_filter
        zoom = zoom_filter(fx.get("punch")) if fx.get("zoom", True) else ""
    cut = keep is not None and len(keep) > 1
    pre = ""
    if cut:
        from src.cuts import select_expr
        expr = select_expr(keep)
        pre = f"select='{expr}',setpts=N/FRAME_RATE/TB"
    fc = build_filter(ass.resolve() if ass else None, cwd, cam_box, size if cam_box or track or duo else None, zoom,
                      pre, canvas=None if cam_box else canvas, track=None if cam_box else track, duo=duo)
    if cut:
        fc += f";[{amap.rstrip('?')}]aselect='{expr}',asetpts=N/SR/TB[vcut]"
        amap = "[vcut]"
    if fx:
        voice = amap.strip("[]?")
        first = inputs.count("-i")
        if cut:
            from src.cuts import total
            dur = total(keep)
        else:
            dur = (end - start) if end is not None else float(subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                capture_output=True, text=True).stdout or 0)
        extra, afilter = audio_plan(voice, first, fx.get("punch"), dur, fx.get("seed", 0), fx.get("music", True))
        inputs = [*inputs, *extra]
        fc += ";" + afilter
        amap = "[aout]"
    cmd = ["ffmpeg", "-y", "-v", "error", *inputs,
           "-filter_complex", fc,
           "-map", "[out]", "-map", amap, *video_encoder(), "-r", "30",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out.resolve())]
    subprocess.run(cmd, check=True, cwd=cwd)
    return out


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip() or 0)


def join_hook(hook: Path, main: Path, out: Path, fade: float = 0.2) -> float:
    """Hook pendek di depan clip utama, disambung kilatan putih (xfade) dan crossfade audio.
    Return durasi akhir."""
    hd = duration(hook)
    fc = (f"[0:v]fps=30,settb=AVTB,setpts=PTS-STARTPTS[h];[1:v]fps=30,settb=AVTB,setpts=PTS-STARTPTS[m];"
          f"[h][m]xfade=transition=fadewhite:duration={fade}:offset={max(hd - fade, 0.1):.3f},format=yuv420p[v];"
          f"[0:a]aresample=48000[ha];[1:a]aresample=48000[ma];[ha][ma]acrossfade=d={fade}[a]")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(hook), "-i", str(main), "-filter_complex", fc,
           "-map", "[v]", "-map", "[a]", *video_encoder(), "-r", "30",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return hd + duration(main) - fade


def main(argv: list[str]) -> None:
    if len(argv) < 3:
        print("usage: python -m src.render <src.mp4> <out.mp4> [captions.ass] [--canvas]")
        sys.exit(1)
    rest = [a for a in argv[3:] if not a.startswith("--")]
    ass = Path(rest[0]) if rest else None
    out = render_vertical(Path(argv[1]), Path(argv[2]), ass, canvas=1.0 if "--canvas" in argv else None)
    print(f"saved : {out}")


if __name__ == "__main__":
    main(sys.argv)
