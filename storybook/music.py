"""Background music: a tagged library shared by every story, a mood for each page, and the music bed for a video.

- Library: tracks you upload (or generate) once, each with mood tags (aventura, misterio, dormir…), in music/.
- Moods: a story can mark them with "[Música: misterio]" lines; otherwise each page's mood is guessed from its
  words. Pages are grouped into sections (a few pages at least) so the music doesn't jump around.
- Each section gets the best-matching track; the bed crossfades between sections, dips under the narration
  ("ducking") and swells between pages, on the cover and on the end card.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import unicodedata
from pathlib import Path

import numpy as np

from . import pages as P

APP = Path(__file__).resolve().parent.parent
MUSIC = APP / "music"
LIB = MUSIC / "library.json"
RATE = 48000

# mood tag -> (emoji, label, words that suggest it in a page's text or picture line)
MOODS: dict[str, tuple[str, str, list[str]]] = {
    "aventura": ("🗺️", "aventura", ["portal", "viaje", "explor", "mision", "mapa", "montana", "puente", "castillo",
                                     "ciudad", "descubri", "camino", "tunel", "isla", "desafio", "expedicion",
                                     "adventure", "journey", "explore", "map", "quest"]),
    "accion": ("⚡", "acción", ["corr", "persigu", "escap", "rapid", "salt", "atrap", "disparad", "temblar",
                               "sin control", "prisa", "volando", "empujan", "run", "chase", "escape", "hurry"]),
    "misterio": ("🔍", "misterio", ["misterio", "extran", "abandonad", "oscur", "secreto", "escondid", "sombra",
                                   "callejon", "susurr", "desaparec", "robando", "nadie", "mystery", "strange",
                                   "secret", "dark", "hidden"]),
    "tension": ("😬", "tensión", ["peligro", "imposible", "frustr", "no funciona", "apagarian", "para siempre",
                                 "miedo", "rompio", "roto", "danger", "afraid", "impossible"]),
    "alegre": ("😄", "alegre", ["rie", "risa", "rieron", "fiesta", "galleta", "merienda", "divert", "broma",
                               "sonri", "emocionad", "jug", "happy", "laugh", "party", "fun"]),
    "magica": ("✨", "mágica", ["magic", "estrella", "brill", "destell", "luz", "lumin", "encantad", "hada",
                               "mariposa", "constelacion", "dorad", "sparkle", "glow"]),
    "tierna": ("🤗", "tierna", ["abraz", "carino", "ternura", "suavecito", "acarici", "se sento", "explico",
                               "comprend", "amig", "ayudar", "perdon", "hug", "gentle", "friend"]),
    "triunfo": ("🏆", "triunfo", ["lo lograron", "consiguieron", "recuper", "campanas", "celebr", "victoria",
                                 "ilumino", "salvar", "regal", "won", "celebrat", "saved"]),
    "dormir": ("🌙", "para dormir", ["noche", "dormid", "cama", "almohada", "sueno", "cerro los ojos", "buro",
                                    "bostez", "acurruc", "lullaby", "sleep", "bed", "night"]),
    "calma": ("🍃", "calma", ["tranquil", "tarde", "sol", "jardin", "paz", "calm", "quiet", "peaceful"]),
}
# moods that can stand in for each other when the library has no exact match
NEAR = {"aventura": ["accion", "magica", "triunfo"], "accion": ["aventura", "tension"],
        "misterio": ["tension", "magica"], "tension": ["misterio", "accion"],
        "alegre": ["aventura", "triunfo", "tierna"], "magica": ["aventura", "calma", "tierna"],
        "tierna": ["calma", "dormir", "magica"], "triunfo": ["alegre", "aventura"],
        "dormir": ["tierna", "calma"], "calma": ["tierna", "magica", "dormir"]}
MIN_SECTION = 3          # pages — shorter mood runs are merged into a neighbor
XF = 3.0                 # seconds of crossfade between section tracks


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


ALIASES = {"happy": "alegre", "feliz": "alegre", "adventure": "aventura", "mystery": "misterio",
           "suspenso": "misterio", "action": "accion", "magic": "magica", "magical": "magica", "calm": "calma",
           "tranquila": "calma", "relax": "calma", "sleep": "dormir", "lullaby": "dormir", "cuna": "dormir",
           "cancion de cuna": "dormir", "tender": "tierna", "sweet": "tierna", "dulce": "tierna",
           "tension": "tension", "suspense": "tension", "triumph": "triunfo", "victory": "triunfo",
           "epica": "triunfo", "divertida": "alegre", "fun": "alegre", "funny": "alegre"}


def mood_key(word: str) -> str | None:
    w = _norm(word).strip(" .:!¡")
    if w in ALIASES:
        return ALIASES[w]
    for k, (_, label, _) in MOODS.items():
        if w in (k, _norm(label)) or w.startswith(k[:5]):
            return k
    return None


# ---------------------------------------------------------------- library
def library() -> list[dict]:
    try:
        return json.loads(LIB.read_text())
    except Exception:
        return []


def _save(items: list[dict]) -> None:
    MUSIC.mkdir(exist_ok=True)
    tmp = LIB.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2))
    tmp.replace(LIB)


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:30] or "pista"


def clean_tags(tags) -> list[str]:
    out = []
    for t in (tags if isinstance(tags, list) else re.split(r"[,;]", tags or "")):
        k = mood_key(t) or _slug(t)
        if k and k not in out:
            out.append(k)
    return out


def add(name: str, src: Path, tags, source: str = "upload", prompt: str = "") -> dict:
    """Store a track: loudness-matched (so every track sits at the same level), stereo 48 kHz AAC."""
    MUSIC.mkdir(exist_ok=True)
    tid = f"{_slug(name)}-{int(time.time()) % 100000}"
    out = MUSIC / f"{tid}.m4a"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-af", "loudnorm=I=-18:TP=-1.5",
                    "-ar", str(RATE), "-ac", "2", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(out)], capture_output=True, text=True).stdout.strip() or 0)
    if dur < 5:
        out.unlink(missing_ok=True)
        raise ValueError("That track is too short — use at least 10 seconds of music.")
    item = {"id": tid, "name": name.strip() or tid, "file": out.name, "tags": clean_tags(tags),
            "duration": round(dur, 1), "source": source, "prompt": prompt, "added": time.time()}
    _save(library() + [item])
    return item


def update(tid: str, name: str | None = None, tags=None) -> dict:
    items = library()
    for it in items:
        if it["id"] == tid:
            if name is not None and name.strip():
                it["name"] = name.strip()
            if tags is not None:
                it["tags"] = clean_tags(tags)
            _save(items)
            return it
    raise KeyError(tid)


def delete(tid: str) -> None:
    items = library()
    for it in items:
        if it["id"] == tid:
            (MUSIC / it["file"]).unlink(missing_ok=True)
    _save([it for it in items if it["id"] != tid])


def track_path(tid: str) -> Path | None:
    for it in library():
        if it["id"] == tid:
            p = MUSIC / it["file"]
            return p if p.exists() else None
    return None


# ---------------------------------------------------------------- moods and sections
WEIGHT = {"magica": 0.55, "calma": 0.7}   # these show up in almost every page of a fairy tale


def _scores(text: str) -> dict[str, float]:
    t = " " + _norm(text) + " "
    return {k: WEIGHT.get(k, 1.0) * sum(t.count(" " + w) + 0.5 * t.count(w) for w in words)
            for k, (_, _, words) in MOODS.items()}


def guess_mood(text: str) -> tuple[str, float]:
    """Best mood for a page from its words (and picture line). Returns (mood, confidence score)."""
    sc = _scores(text)
    k = max(sc, key=sc.get)
    return (k, sc[k]) if sc[k] > 0 else ("calma", 0.0)


def page_moods(slides: list[dict]) -> list[tuple[str, str]]:
    """(mood, how) for every slide — how is 'story' (a [Música: …] line), 'manual' (chosen in the app) or 'auto'.
    Auto moods look at the neighboring pages too, so one exciting sentence doesn't flip the music."""
    raw = [_scores(f"{s.get('text', '')} {s.get('scene') or ''}") for s in slides]
    weights = (0.35, 0.7, 1.0, 0.7, 0.35)
    out = []
    for i, s in enumerate(slides):
        if s.get("mood_manual"):
            out.append((s["mood_manual"], "manual"))
        elif s.get("mood"):
            out.append((s["mood"], "story"))
        else:
            acc = {k: 0.0 for k in MOODS}
            for d, w in zip(range(-2, 3), weights):
                j = i + d
                if 0 <= j < len(raw):
                    for k, v in raw[j].items():
                        acc[k] += w * v
            k = max(acc, key=acc.get)
            out.append((k if acc[k] > 0 else "calma", "auto"))
    return out


def sections(slides: list[dict]) -> list[dict]:
    """Group slides (cover first) into music sections: [{start, end, mood, how}] with end inclusive."""
    moods = page_moods(slides)
    if not moods:
        return []
    fixed = [how != "auto" for _, how in moods]
    if any(fixed):
        # Marks (story lines or choices in the app) rule: each holds until the next one.
        seq, cur = [], next(m for (m, _), fx in zip(moods, fixed) if fx)
        for (m, how), fx in zip(moods, fixed):
            if fx:
                cur = m
            seq.append(cur)
    else:
        seq = [m for m, _ in moods]
    runs = []
    for i, m in enumerate(seq):
        if runs and runs[-1]["mood"] == m:
            runs[-1]["end"] = i
        else:
            runs.append({"start": i, "end": i, "mood": m})
    if not any(fixed):
        # Too-short runs join the neighbor whose mood fits them better (a bedtime ending may stay short).
        raw = [_scores(f"{s.get('text', '')} {s.get('scene') or ''}") for s in slides]
        while len(runs) > 1:
            short = [k for k, r in enumerate(runs) if r["end"] - r["start"] + 1 < MIN_SECTION
                     and not (k == len(runs) - 1 and r["mood"] == "dormir")]
            if not short:
                break
            k = min(short, key=lambda k: runs[k]["end"] - runs[k]["start"])
            r = runs[k]
            cands = [n for n in (k - 1, k + 1) if 0 <= n < len(runs)]
            fit = lambda n: sum(raw[i][runs[n]["mood"]] for i in range(r["start"], r["end"] + 1))
            n = max(cands, key=lambda n: (fit(n), runs[n]["end"] - runs[n]["start"]))
            a, b = sorted((k, n))
            runs[a:b + 1] = [{"start": runs[a]["start"], "end": runs[b]["end"], "mood": runs[n]["mood"]}]
            merged = []
            for x in runs:
                if merged and merged[-1]["mood"] == x["mood"]:
                    merged[-1]["end"] = x["end"]
                else:
                    merged.append(x)
            runs = merged
    if not any(fixed) and len(slides) > 4:
        # A bedtime ending gets its lullaby: the last pages that talk about night/sleep.
        raw = [_scores(f"{s.get('text', '')} {s.get('scene') or ''}") for s in slides]
        k = len(slides)
        while k > len(slides) - 4 and raw[k - 1]["dormir"] > 0:
            k -= 1
        if k < len(slides) - 1 and runs[-1]["mood"] != "dormir":
            last = runs[-1]
            if k <= last["start"]:
                last["mood"] = "dormir"
            else:
                runs[-1] = {**last, "end": k - 1}
                runs.append({"start": k, "end": len(slides) - 1, "mood": "dormir"})
    for r in runs:
        r["how"] = "story" if any(fixed[i] for i in range(r["start"], r["end"] + 1)) else "auto"
    return runs


def choose_tracks(secs: list[dict], pins: dict | None = None) -> list[dict]:
    """Give each section a library track: pinned in the app, else best tag match, avoiding the same track twice
    in a row when there's a choice."""
    lib = library()
    pins = pins or {}
    prev = None
    for s in secs:
        pin = pins.get(str(s["start"]))
        if pin and any(t["id"] == pin for t in lib):
            s["track"], s["pinned"] = pin, True
            prev = pin
            continue

        def score(t):
            tags = t.get("tags", [])
            sc = 3 if s["mood"] in tags else (1 if any(n in tags for n in NEAR.get(s["mood"], [])) else 0)
            return sc - (1.5 if t["id"] == prev else 0)
        best = max(lib, key=score, default=None)
        s["track"] = best["id"] if best and score(best) > 0 else (best["id"] if best else None)
        s["pinned"] = False
        prev = s["track"]
    return secs


# ---------------------------------------------------------------- the music bed for a video
def _decode(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "f32le", "-ac", "2", "-ar", str(RATE), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def _fit(a: np.ndarray, n: int) -> np.ndarray:
    """Loop a track to n samples, crossfading the loop point so it doesn't click."""
    if len(a) >= n:
        return a[:n].copy()
    xf = min(int(2.0 * RATE), len(a) // 4)
    out = a.copy()
    ramp = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
    while len(out) < n:
        head = a.copy()
        out[-xf:] = out[-xf:] * (1 - ramp) + head[:xf] * ramp
        out = np.concatenate([out, head[xf:]])
    return out[:n]


def bed(spans: list[tuple[float, float, Path]], total: float, narration: np.ndarray, narration_rate: int,
        volume: float, duck: float = 0.15) -> np.ndarray:
    """spans: (start_s, end_s, track) per section. Returns stereo float32 at RATE, ducked under the narration."""
    n_total = int(total * RATE) + RATE
    out = np.zeros((n_total, 2), dtype=np.float32)
    cache: dict[Path, np.ndarray] = {}
    for k, (t0, t1, path) in enumerate(spans):
        if path not in cache:
            cache[path] = _decode(path)
        first, last = k == 0, k == len(spans) - 1
        s0 = max(0.0, t0 - (0 if first else XF / 2))
        s1 = min(total, t1 + (0 if last else XF / 2))
        n = int((s1 - s0) * RATE)
        seg = _fit(cache[path], n)
        fi = int((1.5 if first else XF) * RATE)
        fo = int((3.0 if last else XF) * RATE)
        if fi:
            seg[:fi] *= np.linspace(0, 1, min(fi, n), dtype=np.float32)[:, None][:len(seg[:fi])]
        if fo:
            seg[-fo:] *= np.linspace(1, 0, min(fo, n), dtype=np.float32)[:, None][-len(seg[-fo:]):]
        i0 = int(s0 * RATE)
        out[i0:i0 + n] += seg[: max(0, n_total - i0)]
    # ducking: follow the narration's loudness — music dips while someone speaks, swells in the pauses
    voice = np.abs(narration.astype(np.float32))
    hop = max(1, narration_rate // 100)                      # 10 ms frames
    frames = voice[: len(voice) // hop * hop].reshape(-1, hop).max(axis=1)
    speaking = frames > 0.02
    # hold through the short gaps between words and sentences (only real pauses between pages let it swell)…
    hold, ahead = 90, 30                                     # 0.9 s hold, 0.3 s look-ahead (10 ms frames)
    idx = np.flatnonzero(speaking)
    held = np.zeros(len(speaking), dtype=bool)
    for a, b in zip(np.maximum(idx - ahead, 0), np.minimum(idx + hold, len(speaking))):
        held[a:b] = True
    # …and start dipping a moment *before* the voice, so the first word never lands on loud music
    speaking = held.astype(np.float32)
    env = np.empty_like(speaking)
    level, att, rel = 0.0, 1 - np.exp(-1 / 12), 1 - np.exp(-1 / 70)   # ~120 ms down, ~700 ms back up
    for i, v in enumerate(speaking):
        level += (v - level) * (att if v > level else rel)
        env[i] = level
    gain_f = 1.0 - (1.0 - duck) * env                        # 1 in pauses, `duck` while talking
    t_f = (np.arange(len(gain_f)) + 0.5) * hop / narration_rate
    t_o = np.arange(n_total) / RATE
    gain = np.interp(t_o, t_f, gain_f, left=1.0, right=1.0).astype(np.float32)
    return out * (gain[:, None] * volume)
