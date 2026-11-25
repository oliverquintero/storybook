"""Kid-friendly on-screen design: bubbly title, storybook caption card, read-along highlight."""
from __future__ import annotations

import math
import random
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = Path(__file__).resolve().parent.parent / "fonts"
TITLE_TTF = FONTS / "LuckiestGuy-Regular.ttf"
TEXT_TTF = FONTS / "Fredoka[wdth,wght].ttf"

# Bright, friendly palette (title letters, character names, card borders).
SUN, CORAL, SKY, GRASS, GRAPE, ORANGE, PINK = (
    (255, 201, 60), (255, 107, 107), (77, 150, 255), (88, 196, 104), (155, 93, 229), (255, 140, 66), (255, 105, 180))
RAINBOW = [CORAL, ORANGE, SUN, GRASS, SKY, GRAPE, PINK]
NAME_COLORS = [ORANGE, SKY, PINK, (176, 110, 60), GRASS, GRAPE, CORAL]
INK = (45, 48, 71)
PAPER = (255, 249, 236)
OUTLINE = (58, 36, 22)
HIGHLIGHT = (255, 217, 61)


def _font(path: Path, size: int, weight: str | None = None):
    f = ImageFont.truetype(str(path), size)
    if weight:
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
    return f


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn" and c.isalnum())


# ------------------------------------------------------------------ stars
def _star(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill, outline=(255, 255, 255), width=4, rot=0.0):
    pts = []
    for k in range(10):
        rad = r if k % 2 == 0 else r * 0.45
        a = rot + math.pi / 2 + k * math.pi / 5
        pts.append((cx + rad * math.cos(a), cy - rad * math.sin(a)))
    draw.polygon(pts, fill=fill, outline=outline, width=width)


# ------------------------------------------------------------------ bubbly title
def title_block(text: str, max_w: int, size: int, seed: int = 3, stars: bool = True) -> Image.Image:
    """Multicolor cartoon title: each letter its own color, slight tilt, white + dark outline, shadow."""
    rnd = random.Random(seed)
    text = text.upper()
    while True:
        font = _font(TITLE_TTF, size)
        lines = _wrap_simple(text, font, max_w)
        if len(lines) <= 3 or size <= 60:
            break
        size -= 8
    stroke_w, out_w = max(6, size // 11), max(10, size // 7)
    track = out_w * 0.9                      # letters with fat outlines need air between them
    lh = int(size * 1.12)
    widths = [_line_w(l, font, track) for l in lines]
    pad = out_w * 3 + 40
    W = int(max(widths)) + pad * 2
    H = lh * len(lines) + pad * 2
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    color_i = rnd.randrange(len(RAINBOW))
    for li, line in enumerate(lines):
        x = (W - widths[li]) / 2
        y = pad + li * lh
        for ch in line:
            adv = _adv(ch, font, track)
            if ch.strip():
                is_punct = not ch.isalnum()
                col = SUN if is_punct else RAINBOW[color_i % len(RAINBOW)]
                glyph, (ox, oy) = _glyph(ch, font, col, stroke_w, out_w)
                w0, h0 = glyph.size
                glyph = glyph.rotate(0 if is_punct else rnd.uniform(-7, 7), resample=Image.BICUBIC, expand=True)
                # keep the glyph on its baseline: text origin sits at (x, y)
                gx = int(x - ox - (glyph.width - w0) / 2)
                gy = int(y - oy - (glyph.height - h0) / 2 + (0 if is_punct else rnd.uniform(-size * 0.04, size * 0.04)))
                img.alpha_composite(glyph, (max(gx, 0), max(gy, 0)))
                color_i += 0 if is_punct else 1
            x += adv
    # soft drop shadow under everything
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow.putalpha(img.getchannel("A").point(lambda a: int(a * 0.35)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(8))
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.alpha_composite(shadow, (0, 10))
    out.alpha_composite(img)
    out = out.crop(out.getbbox())
    if stars:
        out = _add_stars(out, size, rnd)
    return out


def _glyph(ch: str, font, color, stroke_w: int, out_w: int) -> Image.Image:
    bbox = font.getbbox(ch, stroke_width=out_w)
    w, h = bbox[2] - bbox[0] + out_w * 2, bbox[3] - bbox[1] + out_w * 2
    g = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(g)
    o = (out_w - bbox[0], out_w - bbox[1])
    d.text(o, ch, font=font, fill=OUTLINE, stroke_width=out_w, stroke_fill=OUTLINE)
    d.text(o, ch, font=font, fill=(255, 255, 255), stroke_width=stroke_w, stroke_fill=(255, 255, 255))
    d.text(o, ch, font=font, fill=color)
    # little shine on the upper part of the letter
    shine = Image.new("RGBA", g.size, (0, 0, 0, 0))
    ImageDraw.Draw(shine).text(o, ch, font=font, fill=(255, 255, 255, 70))
    mask = Image.new("L", g.size, 0)
    ImageDraw.Draw(mask).rectangle((0, 0, w, max(1, h * 0.45)), fill=255)
    g.alpha_composite(Image.composite(shine, Image.new("RGBA", g.size, (0, 0, 0, 0)), mask))
    return g, o


def _add_stars(img: Image.Image, size: int, rnd: random.Random) -> Image.Image:
    m = int(size * 0.55)
    out = Image.new("RGBA", (img.width + 2 * m, img.height + m), (0, 0, 0, 0))
    out.alpha_composite(img, (m, m // 2))
    d = ImageDraw.Draw(out)
    spots = [(m * 0.5, m * 0.9, 0.42), (out.width - m * 0.5, m * 0.7, 0.36),
             (m * 0.65, out.height - m * 0.6, 0.26), (out.width - m * 0.7, out.height - m * 0.5, 0.3)]
    for (cx, cy, s), col in zip(spots, [SUN, PINK, SKY, SUN]):
        _star(d, cx, cy, size * s, col, width=max(3, size // 30), rot=rnd.uniform(-0.3, 0.3))
    return out


def _wrap_simple(text: str, font, max_w: int) -> list[str]:
    track = max(10, font.size // 7) * 0.9
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if _line_w(trial, font, track) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    return lines + ([cur] if cur else [])


def _adv(ch: str, font, track: float) -> float:
    if ch == " ":
        return font.getlength(" ") * 1.6 + track
    if ch == ".":
        return font.getlength(".") + track * 0.7          # "..." as a tidy trail of separate dots
    return font.getlength(ch) + track


def _line_w(s: str, font, track: float = 0.0) -> float:
    return sum(_adv(c, font, track) for c in s) - track


def pop_frames(block: Image.Image, canvas: tuple[int, int], center: tuple[int, int], fps: int = 30,
               dur: float = 0.55) -> tuple[list[Image.Image], tuple[int, int]]:
    """Bouncy pop-in: frames of a fixed-size region + its top-left position on the video."""
    cw, ch = int(block.width * 1.14), int(block.height * 1.14)
    pos = (int(center[0] - cw / 2), int(center[1] - ch / 2))
    frames = []
    n = max(2, int(dur * fps))
    for k in range(n + 1):
        t = k / n
        c1, c3 = 1.9, 2.9  # easeOutBack
        s = 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2
        s = max(0.05, 0.25 + 0.75 * s)
        bw, bh = max(1, int(block.width * s)), max(1, int(block.height * s))
        f = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        b = block.resize((bw, bh), Image.LANCZOS)
        if t < 0.35:
            b.putalpha(b.getchannel("A").point(lambda a, t=t: int(a * t / 0.35)))
        f.alpha_composite(b, ((cw - bw) // 2, (ch - bh) // 2))
        frames.append(f)
    return frames, pos


# ------------------------------------------------------------------ caption card
CARD_MARGIN = 46            # transparent room around the card for the page bubble + shadow


@dataclass
class CaptionLayout:
    card: Image.Image                 # card background (no words)
    inner: tuple[int, int]            # paper card size without the margin
    boxes: list[tuple[int, int, int, int]]  # per-word bbox inside the card image
    words: list[str]
    font: object
    word_fill: list[tuple]


@dataclass
class CaptionStyle:
    size: int
    max_text_w: int
    max_rows: int


def caption_style(orientation: str) -> CaptionStyle:
    if orientation == "portrait":
        return CaptionStyle(size=56, max_text_w=950 - 100, max_rows=2)   # reel safe zone x65–1015
    return CaptionStyle(size=60, max_text_w=1100, max_rows=2)


def text_font(size: int):
    return _font(TEXT_TTF, size, b"SemiBold")


_SENT_END = re.compile(r"[.!?…]+[\"»”’)]*$")
_SOFT_BREAK = re.compile(r"[,;:]+[\"»”’)]*$")


def chunk_words(words: list[str], font, max_w: float, max_rows: int = 2) -> list[list[int]]:
    """Group word indexes into short read-along chunks: one sentence (or part of one) per chunk,
    at most `max_rows` rows, preferring to break long sentences at commas."""
    def rows(idx):
        return len(_wrap_words([words[j] for j in idx], font, max_w))

    sents, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        if _SENT_END.search(w):
            sents.append(cur)
            cur = []
    if cur:
        sents.append(cur)

    chunks: list[list[int]] = []
    for sent in sents:
        piece: list[int] = []
        for i in sent:
            if piece and rows(piece + [i]) > max_rows:
                cut = None
                for k in range(len(piece) - 1, max(0, len(piece) // 2 - 1), -1):
                    if _SOFT_BREAK.search(words[piece[k]]):
                        cut = k + 1
                        break
                if cut and cut < len(piece):
                    chunks.append(piece[:cut])
                    piece = piece[cut:] + [i]
                else:
                    chunks.append(piece)
                    piece = [i]
            else:
                piece.append(i)
        if piece:
            chunks.append(piece)
            # a sentence that spilled over leaves a stub ("suavecito."): even out the last two parts
            if len(chunks) >= 2 and len(piece) <= 3 and chunks[-2][-1] + 1 == piece[0] and chunks[-2][0] in sent:
                both = chunks[-2] + piece
                mid = len(both) // 2
                near = [k for k in range(max(1, mid - 3), min(len(both) - 1, mid + 3))
                        if _SOFT_BREAK.search(words[both[k - 1]])]
                cut = min(near, key=lambda k: abs(k - mid)) if near else mid
                if rows(both[:cut]) <= max_rows and rows(both[cut:]) <= max_rows:
                    chunks[-2:] = [both[:cut], both[cut:]]

    # glue tiny bits ("¡Guau!") onto a neighbour when it still fits
    merged: list[list[int]] = []
    for c in chunks:
        if merged and (len(c) <= 3 or len(merged[-1]) <= 2) and rows(merged[-1] + c) <= max_rows:
            merged[-1] = merged[-1] + c
        else:
            merged.append(c)
    return merged


def caption_card(words: list[str], font, page_no: int | None, characters: list[dict],
                 max_text_w: float, border=SKY) -> CaptionLayout:
    """A compact paper card holding one chunk of the page text."""
    fs = font.size
    pad_x, pad_y = 40, 22
    lines = _wrap_words(words, font, max_text_w)
    lh = int(fs * 1.34)
    space = font.getlength(" ")
    text_w = max(sum(font.getlength(w) for w in ln) + space * (len(ln) - 1) for ln in lines)
    card_w = int(text_w + pad_x * 2 + 10)
    card_h = lh * len(lines) + pad_y * 2
    bw, m = 7, CARD_MARGIN
    img = Image.new("RGBA", (card_w + m * 2, card_h + m * 2), (0, 0, 0, 0))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((m, m + 10, m + card_w, m + card_h + 10), 36, fill=(40, 25, 10, 90))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)))
    d = ImageDraw.Draw(img)
    # 80% opaque paper: the picture shows through a little (drawing replaces pixels, so the shadow doesn't darken it)
    d.rounded_rectangle((m, m, m + card_w, m + card_h), 36, fill=PAPER + (204,), outline=border, width=bw)

    name_color = {_norm(c["name"]): NAME_COLORS[i % len(NAME_COLORS)] for i, c in enumerate(characters)}
    boxes, fills = [], []
    y = m + pad_y
    asc = font.getmetrics()[0]
    for ln in lines:
        lw = sum(font.getlength(w) for w in ln) + space * (len(ln) - 1)
        x = m + (card_w - lw) / 2
        for w in ln:
            ww = font.getlength(w)
            boxes.append((int(x), int(y + lh * 0.5 - asc * 0.62), int(x + ww), int(y + lh * 0.5 + asc * 0.62)))
            fills.append(name_color.get(_norm(w), INK))
            x += ww + space
        y += lh

    if page_no:
        bub = Image.new("RGBA", (84, 84), (0, 0, 0, 0))
        bd = ImageDraw.Draw(bub)
        bd.ellipse((4, 4, 80, 80), fill=CORAL, outline=(255, 255, 255), width=5)
        nf = _font(TITLE_TTF, 40 if page_no < 10 else 33)
        s = str(page_no)
        bb = bd.textbbox((0, 0), s, font=nf)
        bd.text(((84 - (bb[2] - bb[0])) / 2 - bb[0], (84 - (bb[3] - bb[1])) / 2 - bb[1] + 2), s,
                font=nf, fill=(255, 255, 255))
        img.alpha_composite(bub, (m - 38, m - 40))

    return CaptionLayout(card=img, inner=(card_w, card_h), boxes=boxes, words=words, font=font, word_fill=fills)


# ------------------------------------------------------------------ where the text goes
@dataclass
class Spot:
    cx: int          # card center x on the video frame
    y: int           # top edge (anchor "top") or bottom edge (anchor "bottom") of the paper card
    anchor: str
    name: str

    def card_pos(self, layout: CaptionLayout) -> tuple[int, int]:
        w, h = layout.inner
        top = self.y if self.anchor == "top" else self.y - h
        return int(self.cx - w / 2 - CARD_MARGIN), int(top - CARD_MARGIN)


def pick_spot(image_path: Path, frame: tuple[int, int], box: tuple[int, int], orientation: str) -> Spot:
    return pick_spot_scored(image_path, frame, box, orientation)[0]


def pick_spot_scored(image_path: Path, frame: tuple[int, int], box: tuple[int, int],
                     orientation: str) -> tuple[Spot, float]:
    """Find the calmest part of the picture (least detail — sky, ground, walls) that fits the card and
    never covers a face (faces found with macOS Vision; the middle of the picture is avoided as a fallback)."""
    import numpy as np
    W, H = frame
    bw, bh = box
    k = 4
    g = Image.open(image_path).convert("L").resize((W // k, H // k), Image.BILINEAR)
    e = np.asarray(g.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.GaussianBlur(2)), dtype=np.float32)
    gray = np.asarray(g, dtype=np.float32)

    if orientation == "portrait":
        top, bottom = 316, 1248                       # reel safe zone (bubble pokes 40 px above the card)
        span = bottom - top - bh
        cands = [Spot(W // 2, top, "top", "top"),
                 Spot(W // 2, int(top + span * 0.33), "top", "upper"),
                 Spot(W // 2, int(top + span * 0.70), "top", "lower"),
                 Spot(W // 2, bottom, "bottom", "bottom")]
    else:
        side = 80
        xs = {"left": side + bw // 2, "center": W // 2, "right": W - side - bw // 2}
        cands = []
        for yname, y, anchor in (("top", 70, "top"), ("bottom", H - 56, "bottom")):
            for xname, cx in xs.items():
                if xname != "center" and abs(cx - W // 2) < 120:
                    continue
                cands.append(Spot(int(cx), y, anchor, f"{yname}-{xname}"))

    try:
        from . import faces as FACES
        keep = [(a * W, b * H, c * W, d * H) for a, b, c, d in FACES.keep_out(Path(image_path))]
    except Exception:
        keep = []

    best, best_score = cands[-1], 1e9
    for c in cands:
        x0 = c.cx - bw / 2
        y0 = c.y if c.anchor == "top" else c.y - bh
        # sample a slightly bigger area — the slow zoom/pan moves the picture under the card
        gx0, gx1 = int(max(0, x0 - 0.04 * W) / k), int(min(W, x0 + bw + 0.04 * W) / k)
        gy0, gy1 = int(max(0, y0 - 0.04 * H) / k), int(min(H, y0 + bh + 0.04 * H) / k)
        region_e, region_g = e[gy0:gy1, gx0:gx1], gray[gy0:gy1, gx0:gx1]
        if region_e.size == 0:
            continue
        busy = float(region_e.mean()) + 0.15 * float(region_g.std())
        # how much of the card covers the picture's middle (faces live there)
        mx0, mx1, my0, my1 = W * 0.3, W * 0.7, H * 0.3, H * 0.72
        ox = max(0.0, min(x0 + bw, mx1) - max(x0, mx0))
        oy = max(0.0, min(y0 + bh, my1) - max(y0, my0))
        middle = ox * oy / (bw * bh)
        # faces: the card (plus the zoom/pan margin) must not cover any — this outweighs everything else
        px0, px1 = x0 - 0.04 * W, x0 + bw + 0.04 * W
        py0, py1 = y0 - 0.04 * H, y0 + bh + 0.04 * H
        covered = 0.0
        for fx0, fy0, fx1, fy1 in keep:
            ox_ = max(0.0, min(px1, fx1) - max(px0, fx0))
            oy_ = max(0.0, min(py1, fy1) - max(py0, fy0))
            covered += ox_ * oy_ / max(1.0, (fx1 - fx0) * (fy1 - fy0))     # share of that face hidden
        face_w = 0.6 if keep else 1.2          # with real face boxes, the "middle" guess matters less
        score = busy * (1 + face_w * middle) + 400.0 * covered - (0.6 if c.anchor == "bottom" else 0.0)
        if score < best_score:
            best, best_score = c, score
    return best, best_score


def _wrap_words(words: list[str], font, max_w: float) -> list[list[str]]:
    lines, cur = [], []
    space = font.getlength(" ")
    for w in words:
        trial = cur + [w]
        tw = sum(font.getlength(x) for x in trial) + space * (len(trial) - 1)
        if tw <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = [w]
    return lines + ([cur] if cur else [])


def _draw_words(layout: CaptionLayout, img: Image.Image, highlight: int | None) -> None:
    d = ImageDraw.Draw(img)
    asc = layout.font.getmetrics()[0]
    for i, (w, b, col) in enumerate(zip(layout.words, layout.boxes, layout.word_fill)):
        if i == highlight:
            d.rounded_rectangle((b[0] - 9, b[1] - 6, b[2] + 9, b[3] + 8), 16, fill=HIGHLIGHT)
        cy = (b[1] + b[3]) / 2
        d.text((b[0], cy - asc * 0.55), w, font=layout.font, fill=col)


def caption_frame(layout: CaptionLayout, highlight: int | None) -> Image.Image:
    """The card with its words drawn, one optionally highlighted."""
    img = layout.card.copy()
    _draw_words(layout, img, highlight)
    return img
