"""Assemble illustrated, narrated pages into a storybook video with ffmpeg."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image, ImageFilter

from . import design as D
from .voice import SAMPLE_RATE

FPS = 30
XFADE = 0.8        # crossfade between pages (s)
LEAD = 1.0         # silence before narration on each page (s) — covers the crossfade
TAIL = 1.0         # silence after narration (s)
# The cover: the picture alone for 2 s, then the title pops in (centred) and is read; the title fades out and the
# picture stays 1 s more before the crossfade to page 1.
COVER_HOLD = 2.0   # picture alone before the title (s) — the title narration starts with the title
COVER_READ = 0.6   # title stays this long after its narration ends (s)
COVER_FADE = 0.5   # title fade-out (s)
COVER_AFTER = 1.0  # picture alone after the title fades, before the crossfade starts (s)
OUT_SIZES = {"landscape": (1920, 1080), "portrait": (1080, 1920)}

BORDERS = [D.SKY, D.GRASS, D.CORAL, D.GRAPE, D.ORANGE, D.PINK]


@dataclass
class Slide:
    image: Path
    audio: Path | None
    caption: str = ""
    kind: str = "page"   # page | cover | end
    words: list | None = None   # [[start, end], ...] per word of caption.split(), relative to the audio
    page_no: int | None = None


def _overlay_track(s: Slide, i: int, dur: float, W: int, H: int, orientation: str, captions: bool,
                   read_along: bool, characters: list[dict], tmp: Path) -> tuple[Path, tuple[int, int]] | None:
    """Write the slide's animated text layer as an ffconcat image sequence. Returns (list file, position)."""
    portrait = orientation == "portrait"
    steps: list[tuple[Image.Image, float]] = []
    if s.kind in ("cover", "end"):
        if not s.caption.strip():
            return None
        size = (104 if portrait else 120) if s.kind == "cover" else (120 if portrait else 170)
        block = D.title_block(s.caption, int(W * (0.86 if portrait else 0.8)), size, seed=7 + i)
        delay = COVER_HOLD if s.kind == "cover" else 0.25
        frames, pos = D.pop_frames(block, (W, H), (W // 2, H // 2), fps=FPS)   # centred both ways
        blank = Image.new("RGBA", frames[0].size, (0, 0, 0, 0))
        steps.append((blank, delay))
        steps += [(f, 1 / FPS) for f in frames]
        if s.kind == "cover":
            gone = dur - XFADE - COVER_AFTER                 # the title is fully faded out here
            shown = gone - COVER_FADE - delay - len(frames) / FPS
            steps.append((frames[-1], max(0.1, shown)))
            n = max(1, int(COVER_FADE * FPS))
            for k in range(1, n + 1):
                f = frames[-1].copy()
                f.putalpha(f.getchannel("A").point(lambda a, k=k: int(a * (1 - k / n))))
                steps.append((f, 1 / FPS))
            steps.append((blank, max(0.1, dur - gone)))
        else:
            steps.append((frames[-1], max(0.1, dur - delay - len(frames) / FPS)))
    else:
        if not captions or not s.caption.strip():
            return None
        steps, pos = _caption_steps(s, i, dur, W, H, orientation, read_along, characters)
    lst = tmp / f"ov_{i:03d}.ffconcat"
    lines = ["ffconcat version 1.0"]
    cache: dict[int, Path] = {}
    for k, (im, d) in enumerate(steps):
        key = id(im)
        if key not in cache:
            fp = tmp / f"ov_{i:03d}_{k:04d}.png"
            im.save(fp, compress_level=1)
            cache[key] = fp
        lines += [f"file '{cache[key]}'", f"duration {d:.4f}"]
    lines.append(f"file '{cache[id(steps[-1][0])]}'")
    lst.write_text("\n".join(lines) + "\n")
    return lst, pos


def _caption_steps(s: Slide, i: int, dur: float, W: int, H: int, orientation: str, read_along: bool,
                   characters: list[dict]) -> tuple[list[tuple[Image.Image, float]], tuple[int, int]]:
    """Read-along: the page text appears one sentence (chunk) at a time, in the calmest part of the picture."""
    st = D.caption_style(orientation)
    font = D.text_font(st.size)
    words = s.caption.split()
    border = BORDERS[(s.page_no or i) % len(BORDERS)]

    def layout(max_w: int, rows: int):
        ch = D.chunk_words(words, font, max_w, rows)
        cs = [D.caption_card([words[j] for j in c], font, s.page_no, characters, max_w, border) for c in ch]
        return ch, cs, (max(c.inner[0] for c in cs), max(c.inner[1] for c in cs))

    # Try the normal wide card, then a narrower one (3 rows) that fits beside faces; the narrow one has to be
    # clearly better to win, since a wide 2-row card reads more easily.
    options = []
    for max_w, rows, handicap in ((st.max_text_w, st.max_rows, 0.0), (int(st.max_text_w * 0.62), st.max_rows + 1, 3.0)):
        ch, cs, box = layout(max_w, rows)
        spot, score = D.pick_spot_scored(s.image, (W, H), box, orientation)
        options.append((score + handicap, ch, cs, spot))
    _, chunks, cards, spot = min(options, key=lambda o: o[0])
    poss = [spot.card_pos(c) for c in cards]

    rise = 18
    x0 = min(p[0] for p in poss)
    y0 = min(p[1] for p in poss)
    x1 = max(p[0] + c.card.width for p, c in zip(poss, cards))
    y1 = max(p[1] + c.card.height for p, c in zip(poss, cards)) + rise

    def placed(k: int, img: Image.Image, dy: int = 0, alpha: float = 1.0) -> Image.Image:
        f = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
        if alpha < 1:
            img = img.copy()
            img.putalpha(img.getchannel("A").point(lambda a: int(a * alpha)))
        f.alpha_composite(img, (poss[k][0] - x0, poss[k][1] - y0 + dy))
        return f

    # word times on the clip timeline (estimated evenly when there is no narration timing)
    if s.words and len(s.words) == len(words):
        times = [(LEAD + a, LEAD + b) for a, b in s.words]
    else:
        span = max(1.0, dur - LEAD - TAIL)
        n = len(words)
        times = [(LEAD + span * j / n, LEAD + span * (j + 1) / n) for j in range(n)]

    steps: list[tuple[Image.Image, float]] = []
    t = [0.0]

    def hold(img: Image.Image, until: float) -> None:
        if until > t[0] + 1e-4:
            steps.append((img, until - t[0]))
            t[0] = until

    FADE_OUT, FADE_IN = 4, 7
    blank = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    for k, c in enumerate(chunks):
        plain = placed(k, D.caption_frame(cards[k], None))
        if k == 0:
            hold(blank, 0.35)
        else:
            prev_end = times[chunks[k - 1][-1]][1]
            switch = max(prev_end + 0.05, times[c[0]][0] - (FADE_OUT + FADE_IN) / FPS)
            prev = D.caption_frame(cards[k - 1], None)
            hold(placed(k - 1, prev), switch)
            for j in range(1, FADE_OUT + 1):
                hold(placed(k - 1, prev, alpha=1 - j / FADE_OUT), t[0] + 1 / FPS)
        for j in range(1, FADE_IN + 1):
            e = 1 - (1 - j / FADE_IN) ** 3
            hold(placed(k, D.caption_frame(cards[k], None), int(rise * (1 - e)), min(1.0, j / FADE_IN * 1.5)),
                 t[0] + 1 / FPS)
        if read_along:
            for li, wi in enumerate(c):
                ws, we = times[wi]
                end = times[wi + 1][0] if li + 1 < len(c) else we + 0.15
                hold(plain, ws)
                hold(placed(k, D.caption_frame(cards[k], li)), end)
        if k == len(chunks) - 1:
            hold(plain, dur)
    if t[0] < dur:
        hold(steps[-1][0], dur)
    steps.append((steps[-1][0], 0.1))
    return steps, (x0, y0)


def make_end_image(src: Path, out: Path) -> Path:
    im = Image.open(src).convert("RGB")
    im = im.filter(ImageFilter.GaussianBlur(18))
    tint = Image.new("RGB", im.size, (40, 24, 80))      # soft "night-sky" purple, keeps colors cheerful
    Image.blend(im, tint, 0.35).save(out)
    return out


def _motion(i: int, n_frames: int, kind: str) -> str:
    N = max(n_frames - 1, 1)
    p = f"(on/{N})"
    ease = f"(0.5-0.5*cos(PI*{p}))"   # ease-in-out
    cx, cy = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if kind == "end":
        return f"z='1.0':x='{cx}':y='{cy}'"
    if kind == "cover":
        return f"z='1.0+0.10*{ease}':x='{cx}':y='{cy}'"
    m = i % 4
    if m == 0:
        return f"z='1.0+0.12*{ease}':x='{cx}':y='{cy}'"
    if m == 1:
        return f"z='1.12':x='(iw-iw/zoom)*{ease}':y='{cy}'"
    if m == 2:
        return f"z='1.12-0.12*{ease}':x='{cx}':y='{cy}'"
    return f"z='1.12':x='(iw-iw/zoom)*(1-{ease})':y='{cy}'"


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed:\n" + r.stderr[-2500:])


def _audio_len(p: Path | None) -> float:
    if not p or not p.exists():
        return 0.0
    info = sf.info(str(p))
    return info.frames / info.samplerate


def build_video(slides: list[Slide], out_path: Path, *, orientation: str = "landscape",
                captions: bool = True, read_along: bool = True, characters: list[dict] | None = None,
                music: Path | None = None, music_volume: float = 0.35, progress=None,
                music_plan: list[tuple[int, int, Path]] | None = None) -> Path:
    """music: one track for the whole video; music_plan: [(first_slide, last_slide, track)] sections.
    music_volume: 0–1 level of the music in the pauses (it dips under the narration)."""
    W, H = OUT_SIZES[orientation]
    tmp = Path(tempfile.mkdtemp(prefix="storybook_"))
    try:
        return _build(slides, out_path, tmp, W, H, orientation, captions, read_along, characters or [],
                      music, music_volume, progress, music_plan)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _build(slides, out_path, tmp, W, H, orientation, captions, read_along, characters,
           music, music_volume, progress, music_plan=None) -> Path:
    durations: list[float] = []

    for s in slides:
        alen = _audio_len(s.audio)
        if s.kind == "cover":
            durations.append(COVER_HOLD + max(alen, 1.5) + COVER_READ + COVER_FADE + COVER_AFTER + XFADE)
        else:
            durations.append(LEAD + alen + TAIL if alen else (3.5 if s.kind == "end" else 3.0))

    done_count = [0]
    count_lock = threading.Lock()

    def render_clip(i: int) -> Path:
        s, dur = slides[i], durations[i]
        n = int(round(dur * FPS))
        clip = tmp / f"clip_{i:03d}.mp4"
        track = _overlay_track(s, i, dur, W, H, orientation, captions, read_along, characters, tmp)
        zp = (f"scale={W * 2}:{H * 2}:flags=lanczos,"
              f"zoompan={_motion(i, n, s.kind)}:d={n}:s={W}x{H}:fps={FPS}")
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(s.image)]
        if track:
            lst, (ox, oy) = track
            cmd += ["-f", "concat", "-safe", "0", "-i", str(lst), "-filter_complex",
                    f"[0:v]{zp}[bg];[1:v]format=rgba,setpts=PTS-STARTPTS[ov];"
                    f"[bg][ov]overlay={ox}:{oy}:format=auto:eof_action=repeat,format=yuv420p[v]", "-map", "[v]"]
        else:
            cmd += ["-vf", zp + ",format=yuv420p"]
        cmd += ["-frames:v", str(n), "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", str(clip)]
        _run(cmd)
        if progress:
            with count_lock:
                done_count[0] += 1
                progress(done_count[0], len(slides))
        return clip

    with ThreadPoolExecutor(max_workers=4) as pool:
        clips = list(pool.map(render_clip, range(len(slides))))

    # Chain crossfades.
    silent = tmp / "video.mp4"
    if len(clips) == 1:
        silent = clips[0]
    else:
        inputs, parts = [], []
        for c in clips:
            inputs += ["-i", str(c)]
        prev, offset = "[0:v]", 0.0
        for k in range(1, len(clips)):
            offset += durations[k - 1] - XFADE
            label = f"[x{k}]"
            parts.append(f"{prev}[{k}:v]xfade=transition=fade:duration={XFADE}:offset={offset:.3f}{label}")
            prev = label
        _run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(parts),
              "-map", prev, "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", str(silent)])

    # Narration track laid out on the same timeline.
    starts = [0.0]
    for k in range(1, len(slides)):
        starts.append(starts[-1] + durations[k - 1] - XFADE)
    total = starts[-1] + durations[-1]
    track = np.zeros(int(total * SAMPLE_RATE) + SAMPLE_RATE, dtype=np.float32)
    for s, st in zip(slides, starts):
        if s.audio and s.audio.exists():
            a, sr = sf.read(str(s.audio), dtype="float32")
            if a.ndim > 1:
                a = a.mean(axis=1)
            i0 = int((st + (COVER_HOLD if s.kind == "cover" else LEAD)) * SAMPLE_RATE)
            track[i0:i0 + len(a)] += a[: max(0, len(track) - i0)]
    narration = tmp / "narration.wav"
    sf.write(str(narration), track[: int(total * SAMPLE_RATE)], SAMPLE_RATE)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent), "-i", str(narration)]
    spans = []
    if music_plan:
        for k, (a, b, path) in enumerate(music_plan):
            if path and Path(path).exists():
                t0 = starts[a]
                t1 = total if k == len(music_plan) - 1 else starts[min(b + 1, len(starts) - 1)]
                spans.append((t0, t1, Path(path)))
    elif music and music.exists():
        spans = [(0.0, total, music)]
    if spans:
        from . import music as M
        bed = M.bed(spans, total, track, SAMPLE_RATE, music_volume)
        bed_path = tmp / "music.wav"
        sf.write(str(bed_path), bed[: int(total * M.RATE)], M.RATE)
        cmd += ["-i", str(bed_path), "-filter_complex",
                "[1:a]aresample=48000,aformat=channel_layouts=stereo[n];[2:a]aformat=channel_layouts=stereo[m];"
                "[n][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.97[a]",
                "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    cmd += ["-t", f"{total:.3f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", str(out_path)]
    _run(cmd)
    return out_path
