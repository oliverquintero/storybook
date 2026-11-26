"""Project storage: one folder per story under projects/."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

from . import pages as P

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
_lock = threading.RLock()

DEFAULT_CHARACTERS_ES = (
    "Aitana: niña de 9 años, pelo castaño largo y ondulado, ojos cafés, sonrisa valiente, camiseta amarilla y shorts de mezclilla\n"
    "Rohan: niño de 10 años, pelo negro corto, piel morena clara, lentes redondos, sudadera azul\n"
    "Sarita: niña de 7 años, dos coletas negras, vestido rosa, muy curiosa\n"
    "Chiwini: perrita chihuahua pequeña color café claro, orejas grandes, collar rojo"
)


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:40] or "cuento"


def path(pid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]+", pid):
        raise ValueError("bad project id")
    return PROJECTS / pid


def load(pid: str) -> dict:
    with _lock:
        return json.loads((path(pid) / "project.json").read_text())


# Edits made while a job holds the story in memory (choosing or deleting a picture version). The job's next save
# would write its stale copy over them, so every save re-applies them until the job ends.
_OVERRIDES: dict[str, list] = {}


def override(pid: str, fn) -> None:
    with _lock:
        _OVERRIDES.setdefault(pid, []).append(fn)


def clear_overrides(pid: str) -> None:
    with _lock:
        _OVERRIDES.pop(pid, None)


def save(proj: dict) -> dict:
    with _lock:
        for fn in _OVERRIDES.get(proj["id"], []):
            fn(proj)
        d = path(proj["id"])
        d.mkdir(parents=True, exist_ok=True)
        proj["updated"] = time.time()
        tmp = d / "project.json.tmp"
        tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=2))
        tmp.replace(d / "project.json")
        return proj


def list_all() -> list[dict]:
    PROJECTS.mkdir(exist_ok=True)
    out = []
    for f in PROJECTS.glob("*/project.json"):
        try:
            p = json.loads(f.read_text())
            cover = p["slides"][0].get("image") if p.get("slides") else None
            out.append({"id": p["id"], "title": p["title"], "updated": p.get("updated", 0),
                        "pages": len(p.get("slides", [])) - 1, "video": p.get("video"), "cover": cover})
        except Exception:
            continue
    return sorted(out, key=lambda x: -x["updated"])


def characters(proj: dict, people: list[dict] | None = None) -> list[dict]:
    """Global characters this story mentions + the story's own extra ones (see cast.story_cast)."""
    from . import cast
    return cast.story_cast(proj, people)


def _mood(word: str | None) -> str | None:
    if not word:
        return None
    from . import music
    return music.mood_key(word) or music.clean_tags(word)[0]


def build_slides(proj: dict, chars: list[dict] | None = None) -> list[dict]:
    lang, style = proj["lang"], proj["style"]
    chars = characters(proj) if chars is None else chars
    base = proj["seed"]
    cover_scene, pages, moods = P.parse_story_full(proj["story"])
    slides = [{
        "kind": "cover",
        "text": proj["title"],
        "prompt": P.build_cover_prompt(proj["title"], style=style, lang=lang, characters=chars, scene=cover_scene),
        "cast": [c["name"] for c in (P.named_in(cover_scene, chars) if cover_scene else chars)],
        "seed": base,
        "image": None, "audio": None, "duration": 0,
    }]
    prev: list[dict] = []
    for i, ((text, scene), mood) in enumerate(zip(pages, moods), start=1):
        present = P.named_in(scene, chars) if scene else P.characters_in(text, chars, fallback=prev)
        prev = present
        slides.append({
            "kind": "page",
            "text": text,
            "scene": scene,
            "mood": _mood(mood),
            "prompt": P.build_prompt(text, style=style, lang=lang, characters=chars, previous_chars=present, scene=scene),
            "cast": [c["name"] for c in present],
            "seed": base + i * 101,
            "image": None, "audio": None, "duration": 0,
        })
    return slides


def refresh_prompts(old_people: list[dict]) -> int:
    """After the global characters change: rewrite the picture prompts that were still the automatic ones
    (hand-edited prompts are left alone) and mark those pictures for repainting. Returns pages changed."""
    changed = 0
    for f in PROJECTS.glob("*/project.json"):
        with _lock:
            proj = json.loads(f.read_text())
            old = build_slides(proj, characters(proj, old_people))
            new = build_slides(proj)
            if len(old) != len(proj["slides"]):
                continue
            hit = False
            for s, o, n in zip(proj["slides"], old, new):
                if s["prompt"] == o["prompt"] != n["prompt"]:
                    s["prompt"] = n["prompt"]
                    if s.get("image"):
                        s["image_stale"] = True
                    hit, changed = True, changed + 1
            if hit:
                proj["video_stale"] = True
                save(proj)
    return changed


def create(data: dict) -> dict:
    title = (data.get("title") or "Mi cuento").strip()
    pid = f"{time.strftime('%Y%m%d')}-{slugify(title)}-{secrets.token_hex(2)}"
    proj = {
        "id": pid,
        "title": title,
        "story": data.get("story", "").strip(),
        "lang": data.get("lang", "es"),
        "voice": data.get("voice", "ef_dora"),
        "speed": float(data.get("speed", 0.92)),
        "style": data.get("style", "watercolor"),
        "orientation": data.get("orientation", "landscape"),
        "captions": bool(data.get("captions", True)),
        "read_along": bool(data.get("read_along", True)),
        "use_sheets": bool(data.get("use_sheets", True)),
        "painter": data.get("painter", "local") if data.get("painter") in ("local", "openai") else "local",
        "openai_quality": data.get("openai_quality", "medium"),
        "characters": data.get("characters", ""),
        "end_text": data.get("end_text", ""),
        "seed": int(data.get("seed") or secrets.randbelow(900000) + 1000),
        "music": None,
        "video": None,
        "created": time.time(),
    }
    proj["slides"] = build_slides(proj)
    return save(proj)


def end_text(proj: dict) -> str:
    if proj.get("end_text", "").strip():
        return proj["end_text"].strip()
    story = P._norm(proj.get("story", ""))
    if "continuara" in story:
        return "¡Continuará...!"
    if "to be continued" in story:
        return "To be continued..."
    return "¡Fin!" if proj["lang"] == "es" else "The End!"
