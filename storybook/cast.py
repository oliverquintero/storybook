"""Character sheets: one reference picture per character, shared by every story.

Make them anywhere (Nano Banana, ChatGPT, a drawing…) — best is one character per image, full body,
facing forward, plain white background, in the book's style. Pages that include that character are then
painted with FLUX.2 klein using the sheet as a reference, so the character looks the same everywhere.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

from PIL import Image

from . import pages as P
from .project import ROOT, slugify

CAST = ROOT / "cast"


def key(name: str) -> str:
    return slugify(name)


def sheet_key(name: str) -> str:
    """File stem of a sheet: "Aitana" → aitana, "Aitana::pijama" (an outfit) → aitana--pijama."""
    if "::" in name:
        who, outfit = name.split("::", 1)
        return f"{key(who)}--{key(outfit)}"
    return key(name)


def sheet(name: str) -> Path | None:
    p = CAST / f"{sheet_key(name)}.png"
    return p if p.exists() else None


def list_all() -> dict[str, float]:
    """key -> modified time (used as a cache-buster in the UI)."""
    CAST.mkdir(exist_ok=True)
    return {p.stem: p.stat().st_mtime for p in CAST.glob("*.png")}


def save(name: str, data: bytes) -> Path:
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    im.thumbnail((1536, 1536), Image.LANCZOS)
    CAST.mkdir(exist_ok=True)
    out = CAST / f"{sheet_key(name)}.png"
    im.save(out)
    return out


def delete(name: str) -> None:
    (CAST / f"{sheet_key(name)}.png").unlink(missing_ok=True)


_NAMES: tuple = (None, [])


def _saved_names() -> list[str]:
    """Normalized names of the saved characters (cached until characters.json changes)."""
    global _NAMES
    try:
        m = PEOPLE.stat().st_mtime
    except OSError:
        return []
    if _NAMES[0] != m:
        _NAMES = (m, [P._norm(c["name"]) for c in load_people()])
    return _NAMES[1]


def _longer(n: str) -> list[str]:
    """Saved names that contain name `n` as whole words ("aitana pj" for "aitana"), longest first."""
    pat = r"\b" + re.escape(n) + r"\b"
    return sorted({L for L in _saved_names() if len(L) > len(n) and re.search(pat, L)}, key=len, reverse=True)


def mentions(prompt: str, name: str) -> bool:
    n, t = P._norm(name), P._norm(prompt)
    for L in _longer(n):                       # "Aitana PJ" is not a mention of "Aitana"
        t = re.sub(r"\b" + re.escape(L) + r"\b", " ", t)
    return re.search(r"\b" + re.escape(n) + r"\b", t) is not None


# ---------------------------------------------------------------- outfits (same character, other clothes)
_CLOTHES_VERBS = ("viste", "lleva", "wears", "is wearing")


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]


def _verb(sentence: str) -> str | None:
    t = P._norm(sentence)
    return next((v for v in _CLOTHES_VERBS if t.startswith(v + " ")), None)


def apply_clothes(description: str, clothes: str) -> str:
    """The description with the outfit's clothes instead of the usual ones: each "Viste…"/"Lleva…" sentence of
    the outfit replaces the description's sentence with the same verb (face, hair and age stay)."""
    new = _sentences(clothes)
    if new and not _verb(new[0]):
        new[0] = "Viste " + new[0][0].lower() + new[0][1:]
    swap = {_verb(x) for x in new if _verb(x)}
    keep = [x for x in _sentences(description) if _verb(x) not in swap]
    out = " ".join(x if x.endswith((".", "!", "?")) else x + "." for x in new + keep)
    return out


def outfit_of(c: dict, outfit: str) -> dict | None:
    return next((o for o in c.get("outfits") or [] if key(o["name"]) == key(outfit)), None)


def tagged_outfit(prompt: str, c: dict) -> str | None:
    """An outfit written right after the name in a picture line: "Aitana (pijama) acomoda…"."""
    for m in re.finditer(_name_re(c["name"]) + r"\s*\(\s*([^)]{1,40}?)\s*\)", prompt, flags=re.I):
        o = outfit_of(c, m.group(1))
        if o:
            return o["name"]
    return None


def strip_outfit_tags(prompt: str, chars: list[dict]) -> str:
    """Remove "(pijama)" after a name before painting — the outfit goes in through the description and sheet."""
    for c in chars:
        names = [re.escape(o["name"]) for o in c.get("outfits") or []]
        if names:
            prompt = re.sub("(" + _name_re(c["name"]) + r")\s*\(\s*(?:" + "|".join(names) + r")\s*\)",
                            lambda m: m.group(1), prompt, flags=re.I)
    return prompt


def head_ref(p: Path) -> Path:
    """The head and hair from a full-body sheet (cast/_heads/), for an outfit with no sheet of its own: the face
    stays the same, and the usual clothes aren't shown — given the whole sheet, the model copies them."""
    out = CAST / "_heads" / p.name
    if out.exists() and out.stat().st_mtime >= p.stat().st_mtime:
        return out
    im = Image.open(p).convert("RGBA")
    W, H = im.size
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(bg, im).convert("RGB")
    box = Image.eval(flat.convert("L"), lambda v: 255 if v < 245 else 0).getbbox() or (0, 0, W, H)
    x0, y0, x1, y1 = box
    bottom = y0 + 0.26 * (y1 - y0)                     # head + hair of a full-body sheet
    try:
        from . import faces
        fs = faces.detect(p).get("faces") or []
        if fs:
            f = max(fs, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
            fy1, fh = f[3] * H, (f[3] - f[1]) * H
            bottom = min(bottom, fy1 + 0.5 * fh)       # just under the chin: no collar, no shirt
    except Exception:
        pass
    pad = 0.04 * (x1 - x0)
    crop = flat.crop((max(0, int(x0 - pad)), max(0, int(y0 - pad)), min(W, int(x1 + pad)), int(bottom)))
    out.parent.mkdir(exist_ok=True)
    crop.save(out)
    return out


def dress(c: dict, outfit: str) -> dict:
    """A copy of character c wearing `outfit`: its clothes in the description, its sheet if it has one
    (else only the head of the usual sheet, and the prompt says the clothes come from the words)."""
    o = outfit_of(c, outfit)
    if not o:
        return c
    own = sheet(f"{c['name']}::{o['name']}")
    base = sheet(c["name"])
    return {**c, "description": apply_clothes(c["description"], o["clothes"]), "outfit": o["name"],
            "sheet_path": own or (head_ref(base) if base else None), **({} if own else {"clothes_from_text": True})}


def _clothes(desc: str) -> set[str]:
    return {re.sub(r"\s+", " ", x).strip(" .").lower() for x in _sentences(desc or "") if _verb(x)}


def page_look(c: dict, text: str) -> dict:
    """Character c as described for one page only (typed in that page's Personajes line). If the clothes differ
    from the ones in their picture, only the head of the picture is sent, so the model takes the clothes from the words."""
    out = {**c, "description": text, "page_look": True}
    if animals([c]):          # an animal's look is its fur: its picture would undo the change, so it's described in words
        out["sheet_path"] = None
        return out
    if _clothes(text) != _clothes(c["description"]) and not c.get("clothes_from_text"):
        base = c["sheet_path"] if "sheet_path" in c else sheet(c["name"])
        if base:
            out.update(sheet_path=head_ref(base), clothes_from_text=True)
    return out


def rename_outfit_sheet(name: str, was: str, now: str) -> None:
    """An outfit was renamed: its sheet follows it."""
    a, b = CAST / f"{sheet_key(name + '::' + was)}.png", CAST / f"{sheet_key(name + '::' + now)}.png"
    if was and now and a != b and a.exists() and not b.exists():
        a.rename(b)


def refs_for(prompt: str, characters: list[dict]) -> list[tuple[str, Path]]:
    """Characters named in this picture's prompt that have a sheet, in cast order."""
    out = []
    for c in characters:
        p = c["sheet_path"] if "sheet_path" in c else sheet(c["name"])
        if p and mentions(prompt, c["name"]):
            out.append((c["name"], p))
    return out


def reference_line(names: list[str], lang: str) -> str:
    if lang == "es":
        pairs = ", ".join(f"imagen {k} = {n}" for k, n in enumerate(names, 1))
        return (f"Imágenes de referencia: {pairs}. Dibuja a cada personaje exactamente como en su imagen "
                f"(misma cara, pelo, ropa, colores y proporciones), en el estilo y la pose que pide la escena.")
    pairs = ", ".join(f"image {k} = {n}" for k, n in enumerate(names, 1))
    return (f"Reference images: {pairs}. Draw each character exactly as in their image (same face, hair, "
            f"clothes, colors and proportions), in the style and pose the scene asks for.")


# ---------------------------------------------------------------- global characters
# Characters live here once ("Name: how they look") and every story that mentions them by name uses them —
# same description in the prompts and same sheet — so they look alike from story to story.
PEOPLE = CAST / "characters.json"


def load_people() -> list[dict]:
    if not PEOPLE.exists():
        from .project import DEFAULT_CHARACTERS_ES
        save_people(P.parse_characters(DEFAULT_CHARACTERS_ES))
    try:
        data = json.loads(PEOPLE.read_text())
    except Exception:
        return []
    return [{"name": c["name"].strip(), "description": c["description"].strip(),
             **({"height": c["height"]} if c.get("height") else {}),
             **({"outfits": c["outfits"]} if c.get("outfits") else {})}
            for c in data if c.get("name", "").strip() and c.get("description", "").strip()]


def save_people(people: list[dict]) -> list[dict]:
    CAST.mkdir(exist_ok=True)
    seen, clean = set(), []
    for c in people:
        name, desc = (c.get("name") or "").strip(" -•*\t"), (c.get("description") or "").strip()
        if name and desc and key(name) not in seen:
            seen.add(key(name))
            try:
                h = round(float(c.get("height") or 0))
            except (TypeError, ValueError):
                h = 0
            outfits, oseen = [], set()
            for o in c.get("outfits") or []:
                on, oc = (o.get("name") or "").strip(), (o.get("clothes") or "").strip()
                if on and oc and key(on) not in oseen:
                    oseen.add(key(on))
                    outfits.append({"name": on, "clothes": oc})
            clean.append({"name": name, "description": desc, **({"height": h} if 40 <= h <= 230 else {}),
                          **({"outfits": outfits} if outfits else {})})
    tmp = PEOPLE.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2))
    tmp.replace(PEOPLE)
    return clean


# Typical height (cm) by age, for characters whose height isn't given: the picture models ignore "3 años y medio"
# next to "7 años", but they do follow "X's head reaches Y's shoulder".
AGE_CM = [(1, 75), (2, 87), (3, 96), (4, 103), (5, 110), (6, 116), (7, 122), (8, 128), (9, 133), (10, 138),
          (11, 143), (12, 149), (13, 156), (14, 162), (16, 167), (18, 168)]
AGE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:anos?|years?)(\s+y\s+medio|\s+and\s+a\s+half)?(?:\s*(?:de edad|old))?")


def age(desc: str) -> float | None:
    m = AGE_RE.search(P._norm(desc))
    if not m:
        return None
    return float(m.group(1).replace(",", ".")) + (0.5 if m.group(2) else 0)


def height_cm(c: dict) -> int | None:
    """The character's height: the one saved with it, else estimated from the age in its description."""
    if c.get("height"):
        return int(c["height"])
    a = age(c.get("description", ""))
    if a is None or a > 18:
        return None
    for (a0, h0), (a1, h1) in zip(AGE_CM, AGE_CM[1:]):
        if a <= a1:
            return round(h0 + (h1 - h0) * max(0.0, a - a0) / (a1 - a0))
    return AGE_CM[-1][1]


def story_cast(proj: dict, people: list[dict] | None = None) -> list[dict]:
    """The characters of one story: global characters its title/text mentions by name, plus any extra
    characters written in the story's own field (those win over a global one with the same name)."""
    people = load_people() if people is None else people
    text = f"{proj.get('title', '')}\n{proj.get('story', '')}"
    extra = {key(c["name"]): c for c in P.parse_characters(proj.get("characters", ""))}
    out = [extra.pop(key(c["name"]), c) for c in people if mentions(text, c["name"])]
    return out + list(extra.values())


# ---------------------------------------------------------------- prompts for painting from sheets
_ACCENTS = {"a": "aáàäâ", "e": "eéèëê", "i": "iíìïî", "o": "oóòöô", "u": "uúùüû", "n": "nñ"}


def _name_re(name: str) -> str:
    """Regex for a name that ignores accents and case (María = Maria)."""
    def chars(text):
        o = ""
        for ch in text:
            o += r"\s+" if ch == " " else (f"[{_ACCENTS[ch]}]" if ch in _ACCENTS else re.escape(ch))
        return o
    n = P._norm(name)
    out = chars(n)
    for L in _longer(n):                       # "Aitana" must not match the start of "Aitana PJ"
        if L.startswith(n + " "):
            out += r"(?!" + chars(L[len(n):]) + r"\b)"
    return r"(?<!\w)" + out + r"(?!\w)"


def plan_refs(found: list[tuple[str, Path]], max_refs: int, animals: set[str] = frozenset()) -> list[tuple[list[str], list[Path]]]:
    """Group sheets into at most `max_refs` reference images: one per character, and when there are more
    characters than slots, the last slot becomes a lineup of the rest (left to right)."""
    if len(found) <= max_refs:
        return [([n], [p]) for n, p in found]
    # Own slots first for animals (a dog squeezed into a lineup of kids tends to vanish), then cast order.
    own = sorted(found, key=lambda f: 0 if f[0] in animals else 1)
    head, rest = own[:max_refs - 1], own[max_refs - 1:]
    return [([n], [p]) for n, p in head] + [([n for n, _ in rest], [p for _, p in rest])]


def is_creature_label(name: str) -> bool:
    """Story animals without a saved character get a painted reference labelled "el mapache" (lowercase)."""
    return name[:1].islower()


def reference_text(groups: list[tuple[list[str], list[Path]]], present: list[dict], lang: str,
                   with_count: bool = True) -> str:
    """The "who is in which reference image" instruction for FLUX.2 klein."""
    es = lang == "es"
    parts = []
    for k, (names, _) in enumerate(groups, 1):
        if len(names) == 1:
            parts.append(f"imagen {k} = {names[0]}" if es else f"image {k} = {names[0]}")
        else:
            who = ", ".join(names)
            parts.append(f"imagen {k} = de izquierda a derecha: {who}" if es else f"image {k} = left to right: {who}")
    total = len({key(c["name"]) for c in present} | {key(n) for names, _ in groups for n in names})
    pets = animals(present)
    names = []
    for n in [c["name"] for c in present] + [n for ns, _ in groups for n in ns]:
        if key(n) not in {key(x) for x in names}:
            names.append(n)
    kids = [n for n in names if n not in pets and not is_creature_label(n)]
    pet_names = [n for n in names if n in pets]

    def _and(xs, word):
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + f" {word} " + xs[-1]
    # "N characters in total" let the model add or clone kids. Name exactly who is there instead.
    if es:
        count = ((f"Las únicas personas en la escena son {_and(kids, 'y')}, cada una una sola vez." if len(kids) > 1
                  else f"La única persona en la escena es {kids[0]}, una sola vez.") if kids else "")
        if pet_names:
            count += (f" {pet_names[0]} es el único perro de la escena." if len(pet_names) == 1
                      else f" Las únicas mascotas de la escena son {_and(pet_names, 'y')}.")
    else:
        count = ((f"The only people in the scene are {_and(kids, 'and')}, each one only once." if len(kids) > 1
                  else f"The only person in the scene is {kids[0]}, once.") if kids else "")
        if pet_names:
            count += (f" {pet_names[0]} is the only dog in the scene." if len(pet_names) == 1
                      else f" The only pets in the scene are {_and(pet_names, 'and')}.")
    count = count.strip()
    if with_count == "only":
        return count
    if es:
        return (f"Personajes de referencia: {'; '.join(parts)}. Cada uno idéntico a su imagen (cara, pelo, ropa y colores), "
                f"iluminado por la luz de la escena." + (f" {count}" if with_count else ""))
    return (f"Reference characters: {'; '.join(parts)}. Each identical to their image (face, hair, clothes and colors), "
            f"lit by the scene's light." + (f" {count}" if with_count else ""))


_NEGATIVE = re.compile(r"\b(nunca|jam[aá]s|no usa|no lleva|no tiene|no es|sin lentes|sin gafas|never|not|no|without|doesn'?t|don'?t)\b", re.I)


def positive_only(desc: str) -> str:
    """Drop the sentences that say what a character does NOT have ("nunca usa lentes"): image models can't do
    "no" — naming the glasses puts glasses on them. The sheet already shows the truth."""
    parts = [p.strip(" .") for p in re.split(r"(?<=[.;])\s+", desc or "")]
    return ". ".join(p for p in parts if p and not _NEGATIVE.search(p))


ANIMAL_WORDS = r"\b(perr[oa]s?|perrit[oa]s?|cachorr[oa]|gat[oa]s?|gatit[oa]|conej[oa]|loro|pajar[oa]|caballo|tortuga|hamster|dog|puppy|cat|kitten|bunny|rabbit|bird|horse|turtle)\b"


def animals(chars: list[dict]) -> set[str]:
    return {c["name"] for c in chars if re.search(ANIMAL_WORDS, P._norm(c["description"]))}
