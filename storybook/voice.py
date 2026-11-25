"""Local narration with Kokoro-82M (free, runs on this Mac) + per-word timings for read-along."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path

import numpy as np
import soundfile as sf

SAMPLE_RATE = 24000
FRAME = 600 / SAMPLE_RATE      # one Kokoro duration unit = 600 samples = 25 ms
GAP = 0.25                     # breath between Kokoro chunks (s)

# voice id -> (label, kokoro lang code)
VOICES = {
    "ef_dora": ("Dora — español, femenina", "e"),
    "em_alex": ("Alex — español, masculino", "e"),
    "em_santa": ("Santa — español, masculino grave", "e"),
    "af_heart": ("Heart — English (US), female", "a"),
    "af_bella": ("Bella — English (US), female", "a"),
    "am_michael": ("Michael — English (US), male", "a"),
    "bf_emma": ("Emma — English (UK), female", "b"),
    "bm_george": ("George — English (UK), male", "b"),
}

APP = Path(__file__).resolve().parent.parent
VOICES_DIR = APP / "voices"                    # recorded voices for Chatterbox: <id>.wav + voices.json
CB_PY = APP / ".venv-voice" / "bin" / "python"
STYLES = {"n": ("natural", 0.5, 0.5), "e": ("expresiva", 0.7, 0.35)}   # exaggeration, cfg weight

_pipelines: dict = {}
_lock = threading.Lock()


def _pipeline(lang_code: str):
    with _lock:
        if lang_code not in _pipelines:
            from kokoro import KPipeline  # heavy import, keep lazy
            _pipelines[lang_code] = KPipeline(lang_code=lang_code, repo_id="hexgrad/Kokoro-82M")
        return _pipelines[lang_code]


def _chunk_word_times(phonemes: str, durs: list[int], vocab: dict) -> list[tuple[float, float]]:
    """Start/end (s) of each space-separated phoneme word, from Kokoro's per-phoneme durations."""
    t, k = 0.0, 1                       # durs[0] is the start pad
    words: list[list[float]] = []
    in_word = False
    for c in phonemes:
        d = 0.0
        if c in vocab:
            d = (durs[k] if k < len(durs) else 0) * FRAME
            k += 1
        if c == " ":
            in_word = False
        else:
            if not in_word:
                words.append([t, t])
                in_word = True
            words[-1][1] = t + d
        t += d
    return [(a, b) for a, b in words]


def _proportional(words: list[str], start: float, end: float) -> list[tuple[float, float]]:
    weights = [max(1, len(w.strip(".,;:!?¡¿—-\"'«»…"))) + 1 for w in words]
    total, t, out = sum(weights), start, []
    for w in weights:
        dt = (end - start) * w / total
        out.append((t, t + dt))
        t += dt
    return out


def synthesize(text: str, out_path: Path, voice: str = "ef_dora", speed: float = 0.92,
               lang: str = "es", seed: int = 7) -> tuple[float, list]:
    """Write a WAV for `text`. Returns (duration_s, [[start, end] per word of text.split()])."""
    if voice.startswith("cb:"):
        return _cb_synthesize(text, out_path, voice, speed, lang, seed)
    _, lang = VOICES.get(voice, VOICES["ef_dora"])
    pipe = _pipeline(lang)
    vocab = getattr(pipe.model, "vocab", {}) if pipe.model is not None else {}
    gap = np.zeros(int(SAMPLE_RATE * GAP), dtype=np.float32)
    chunks: list[np.ndarray] = []
    times: list[tuple[float, float]] = []
    offset = 0.0
    for r in pipe(text, voice=voice, speed=speed, split_pattern=r"\n+"):
        if r.audio is None:
            continue
        a = r.audio.numpy() if hasattr(r.audio, "numpy") else np.asarray(r.audio)
        a = a.astype(np.float32)
        dur = len(a) / SAMPLE_RATE
        gwords = (r.graphemes or "").split()
        wt: list[tuple[float, float]] = []
        if r.pred_dur is not None and vocab:
            wt = _chunk_word_times(r.phonemes or "", r.pred_dur.tolist(), vocab)
        if len(wt) != len(gwords):
            wt = _proportional(gwords, 0.05, dur - 0.1)
        times.extend((offset + s, offset + e) for s, e in wt)
        chunks.extend([a, gap])
        offset += dur + GAP
    audio = np.concatenate(chunks[:-1]) if chunks else np.zeros(SAMPLE_RATE, dtype=np.float32)
    total = len(audio) / SAMPLE_RATE
    text_words = text.split()
    if len(times) != len(text_words):
        times = _proportional(text_words, 0.05, total - 0.1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_path), audio, SAMPLE_RATE)
    return total, [[round(s, 3), round(e, 3)] for s, e in times]


# ---------------------------------------------------------------- recorded voices (Chatterbox)
def cb_available() -> bool:
    return CB_PY.exists()


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:30] or "voz"


def custom_voices() -> list[dict]:
    try:
        return json.loads((VOICES_DIR / "voices.json").read_text())
    except Exception:
        return []


def _save_list(items: list[dict]) -> None:
    VOICES_DIR.mkdir(exist_ok=True)
    (VOICES_DIR / "voices.json").write_text(json.dumps(items, ensure_ascii=False, indent=2))


def add_voice(name: str, src: Path) -> dict:
    """Turn any recording into a clean ~20 s reference: trim leading silence, even out the level, 24 kHz mono."""
    vid = _slug(name)
    VOICES_DIR.mkdir(exist_ok=True)
    out = VOICES_DIR / f"{vid}.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-af",
                    "silenceremove=start_periods=1:start_threshold=-45dB,atrim=0:20,highpass=f=70,"
                    "loudnorm=I=-20:TP=-2,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse",
                    "-ar", "24000", "-ac", "1", str(out)], check=True)
    dur = sf.info(str(out)).duration
    if dur < 4:
        out.unlink(missing_ok=True)
        raise ValueError("The recording is too short — record 10 to 20 seconds of reading.")
    items = [v for v in custom_voices() if v["id"] != vid] + [{"id": vid, "name": name.strip()}]
    _save_list(items)
    return {"id": vid, "name": name.strip(), "seconds": round(dur, 1)}


def delete_voice(vid: str) -> None:
    (VOICES_DIR / f"{_slug(vid)}.wav").unlink(missing_ok=True)
    _save_list([v for v in custom_voices() if v["id"] != vid])


def voice_options() -> list[dict]:
    """Every voice for the menus: Kokoro's (by language) + each recorded voice in two styles (any language)."""
    out = [{"id": k, "label": v[0], "lang": "es" if v[1] == "e" else "en"} for k, v in VOICES.items()]
    if cb_available():
        for v in custom_voices():
            for code, (label, _, _) in STYLES.items():
                out.append({"id": f"cb:{v['id']}:{code}", "label": f"🎙️ {v['name']} — {label}", "lang": "any"})
    return out


def voice_ref(voice: str) -> Path | None:
    parts = voice.split(":")
    p = VOICES_DIR / f"{parts[1]}.wav" if len(parts) > 1 else None
    return p if p and p.exists() else None


class _Chatterbox:
    """One long-lived worker process (model stays loaded while a story is narrated)."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def _read(self) -> dict:
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("The Chatterbox voice engine stopped unexpectedly.")
            if line.startswith("@@"):
                return json.loads(line[2:])

    def say(self, **req) -> dict:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self.proc = subprocess.Popen([str(CB_PY), "-u", str(Path(__file__).with_name("cb_worker.py"))],
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True,
                                             env={"PYTORCH_ENABLE_MPS_FALLBACK": "1", "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
                                                  "HOME": str(Path.home())})
                self._read()   # wait for "ready"
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
            res = self._read()
            if not res.get("ok"):
                raise RuntimeError("Chatterbox: " + res.get("error", "failed"))
            return res

    def close(self) -> None:
        with self.lock:
            if self.proc and self.proc.poll() is None:
                self.proc.stdin.close()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None


CB = _Chatterbox()


def unload() -> None:
    """Free the ~5 GB the Chatterbox worker holds."""
    CB.close()


_SENT_END = re.compile(r"[.!?…][\"”»')]*$")


MIN_CHUNK = 7     # words — Chatterbox tends to invent words after very short phrases ("—gritó Aitana.")


def _sentence_groups(words: list[str]) -> list[list[int]]:
    """Word indexes grouped into sentences (long ones split at commas) — Chatterbox reads best in medium chunks:
    short pieces (a dialogue tag like "—gritó Aitana.") are glued to their neighbor."""
    groups, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        n = sum(len(words[k]) + 1 for k in cur)
        if _SENT_END.search(w) or (n > 180 and w.endswith((",", ";", ":"))) or n > 260:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    out: list[list[int]] = []
    for g in groups:
        first = words[g[0]].lstrip("—–-¡¿\"«")
        tag = first[:1].islower()               # "—gritó Aitana." continues the previous line of dialogue
        if out and (tag or len(out[-1]) < MIN_CHUNK or len(g) < MIN_CHUNK) and \
                sum(len(words[k]) + 1 for k in out[-1] + g) <= 300:
            out[-1] = out[-1] + g
        else:
            out.append(g)
    return out


# ---------------------------------------------------------------- checking what was actually said
_whisper_lock = threading.Lock()


def _norm_words(t: str) -> list[str]:
    t = unicodedata.normalize("NFD", t.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9ñ]+", t)


def _heard(wav: Path, lang: str) -> list[tuple[str, float, float]]:
    """(word, start, end) as Whisper hears them (local, MLX)."""
    import mlx_whisper
    with _whisper_lock:
        r = mlx_whisper.transcribe(str(wav), path_or_hf_repo="mlx-community/whisper-large-v3-turbo",
                                   language="en" if lang == "en" else "es", word_timestamps=True,
                                   condition_on_previous_text=False)
    out = []
    for seg in r.get("segments", []):
        for w in seg.get("words", []):
            for x in _norm_words(w["word"]):
                out.append((x, float(w["start"]), float(w["end"])))
    return out


def check_take(expected: str, wav: Path, lang: str) -> dict:
    """Compare a take with its text. Returns {ok, score, cut} — cut = seconds to keep when the only problem is
    extra words at the end (then the tail is trimmed instead of re-recording)."""
    import difflib
    exp = _norm_words(expected)
    heard = _heard(wav, lang)
    hw = [h[0] for h in heard]
    if not exp:
        return {"ok": True, "score": 1.0, "cut": None, "heard": " ".join(hw)}
    sm = difflib.SequenceMatcher(a=exp, b=hw, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    matched = sum(b.size for b in blocks)
    score = matched / max(len(exp), 1)
    last_b = max((b.b + b.size for b in blocks), default=0)          # heard index after the last matched word
    extra_tail = len(hw) - last_b
    inserted = sum(max(0, (n.b - (p.b + p.size))) for p, n in zip(blocks, blocks[1:]))   # words added in between
    cut = heard[last_b - 1][2] + 0.12 if extra_tail > 0 and last_b > 0 else None
    ok = score >= 0.85 and inserted <= 1
    return {"ok": ok, "score": round(score, 3), "inserted": inserted, "extra_tail": extra_tail,
            "cut": cut, "heard": " ".join(hw)}


def _clean(t: str) -> str:
    t = re.sub(r"[—–]", " ", t)                   # dialogue dashes: the voice handles the pause itself
    t = re.sub(r"\s+", " ", t).strip()
    return t


def is_recorded(voice: str) -> bool:
    """Recorded voices (Chatterbox) vary with the seed; Kokoro voices always read a text the same way."""
    return voice.startswith("cb:")


def _cb_synthesize(text: str, out_path: Path, voice: str, speed: float, lang: str, seed: int = 7) -> tuple[float, list]:
    ref = voice_ref(voice)
    if ref is None:
        raise RuntimeError("That recorded voice was deleted — pick another voice.")
    if not cb_available():
        raise RuntimeError("Recorded voices need the Chatterbox engine (.venv-voice) — see the README.")
    _, exag, cfg = STYLES.get(voice.split(":")[-1], STYLES["n"])
    words = text.split()
    chunks, times, offset = [], [], 0.0
    gap = np.zeros(int(SAMPLE_RATE * GAP), dtype=np.float32)
    with tempfile.TemporaryDirectory(prefix="sb_cb_") as td:
        for g, idx in enumerate(_sentence_groups(words)):
            part = _clean(" ".join(words[k] for k in idx))
            # Record, listen back with Whisper, and re-record (new seed) if it said something that isn't there.
            best = None
            for attempt in range(4):
                tmp = Path(td) / f"c{g}_{attempt}.wav"
                CB.say(text=part, ref=str(ref), lang="en" if lang == "en" else "es", exag=exag, cfg=cfg,
                       seed=seed + g + 1000 * attempt, out=str(tmp))
                try:
                    chk = check_take(part, tmp, lang)
                except Exception:           # Whisper unavailable: keep the take as it is
                    chk = {"ok": True, "score": 1.0, "cut": None, "inserted": 0}
                rank = (chk["ok"], chk["score"] - 0.1 * chk.get("inserted", 0))
                if best is None or rank > best[0]:
                    best = (rank, tmp, chk)
                if chk["ok"]:
                    break
            _, tmp, chk = best
            a, sr = sf.read(str(tmp), dtype="float32")
            if chk.get("cut") and chk["cut"] < len(a) / sr - 0.2:    # trailing invented words: trim them
                a = a[: int(chk["cut"] * sr)]
                fade = min(len(a), int(0.05 * sr))
                a[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
            if sr != SAMPLE_RATE:
                a = np.interp(np.linspace(0, len(a), int(len(a) * SAMPLE_RATE / sr), endpoint=False),
                              np.arange(len(a)), a).astype(np.float32)
            # Chatterbox gives no word timings: spread the sentence's time over its words by length.
            dur = len(a) / SAMPLE_RATE
            times += [(offset + s, offset + e) for s, e in _proportional([words[k] for k in idx], 0.08, max(0.2, dur - 0.12))]
            chunks += [a, gap]
            offset += dur + GAP
    audio = np.concatenate(chunks[:-1]) if chunks else np.zeros(SAMPLE_RATE, dtype=np.float32)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tempo = max(0.75, min(1.3, speed / 0.92))   # the speed slider: 0.92 = the voice's own pace
    if abs(tempo - 1) > 0.01:
        with tempfile.TemporaryDirectory(prefix="sb_cb_") as td:
            raw = Path(td) / "raw.wav"
            sf.write(str(raw), audio, SAMPLE_RATE)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(raw), "-af", f"atempo={tempo:.3f}",
                            str(out_path)], check=True)
        times = [(s / tempo, e / tempo) for s, e in times]
    else:
        sf.write(str(out_path), audio, SAMPLE_RATE)
    total = sf.info(str(out_path)).duration
    return total, [[round(s, 3), round(e, 3)] for s, e in times]
