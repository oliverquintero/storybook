"""Build the prompt the picture model actually gets — scene first, short descriptions, under the token limit.

Both picture models read only the first 512 tokens of a prompt and silently drop the rest. Long character
descriptions used to come before the scene, so the scene itself was cut off. This rebuilds every page prompt at
paint time:  style → scene → reference characters → how to tell them apart → other characters → "no text",
shrinking descriptions until it fits.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from . import cast as C

BUDGET = 495   # tokens: the limit is 512 and the chat template around the prompt takes 12

SCENE = ("Escena:", "Scene:", "Ilustración de portada:", "Cover illustration:")
CHARS = ("Personajes:", "Characters:", "Otros personajes:", "Other characters:")
REFS = ("Personajes de referencia:", "Reference characters:", "Para distinguirlos:", "To tell them apart:")
NOTEXT = ("Sin texto", "No text")

_OUTFIT = re.compile(r"\b(viste|lleva|usa|blusa|camis|playera|shorts|pantal|falda|vestido|overol|tenis|zapat|botas|"
                     r"calcet|mo[nñ]o|lentes|gafas|gorra|sombrero|collar|pa[nñ]oleta|chamarra|sudadera|mochila|reloj|"
                     r"pulsera|wears|shirt|dress|skirt|shorts|sneakers|shoes|glasses|bow|hat|cap|collar|jacket|hoodie)", re.I)


@lru_cache(maxsize=1)
def _tokenizer():
    try:
        from transformers import AutoTokenizer
        from .images import KLEIN_Q8
        return AutoTokenizer.from_pretrained(str(Path(KLEIN_Q8) / "tokenizer"))
    except Exception:
        return None


def tokens(text: str) -> int:
    tok = _tokenizer()
    return len(tok(text)["input_ids"]) if tok else int(len(text.split()) * 2.2)


def _blocks(prompt: str) -> dict[str, list[str]]:
    """Split a stored prompt into parts. Lines that don't start a known part continue the previous one
    (multi-paragraph descriptions)."""
    lines = [l.strip() for l in (prompt or "").split("\n")]
    out = {"style": [], "scene": [], "chars": [], "refs": [], "notext": [], "other": []}
    cur = "style"
    for k, l in enumerate(lines):
        if not l:
            continue
        kind = ("scene" if l.startswith(SCENE) else "refs" if l.startswith(REFS) else "chars" if l.startswith(CHARS)
                else "notext" if l.startswith(NOTEXT) else None)
        if kind:
            cur = kind
            out[cur].append(l)
        elif cur == "style" and not out["style"]:
            out["style"].append(l)                # the style line
        elif cur == "style":
            out["other"].append(l)                # your own extra lines before the characters are kept
        elif cur in ("chars", "refs"):
            out[cur][-1] += " " + l            # continuation of a long description
        else:
            out[cur if cur != "notext" else "other"].append(l)
    return out


def _words(s: str, n: int) -> str:
    w = re.sub(r"\s+", " ", s).strip().split()
    return " ".join(w[:n]).rstrip(",;:") if n > 0 else ""


def _sentences(desc: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.;])\s+|\n+", C.positive_only(desc)) if x.strip()]


def _pack(sents: list[str], n: int) -> str:
    """Whole sentences, in the order written, that fit in n words (a sentence that doesn't fit is skipped,
    shorter ones after it may still fit). If even the first doesn't fit, cut it."""
    if n <= 0 or not sents:
        return ""
    first = sents[0]
    if len(first.split()) > n:          # the most important sentence always goes in, shortened if it must
        return _words(first, n)
    out, used = [first.rstrip(".;")], len(first.split())
    for x in sents[1:]:
        w = len(x.split())
        if used + w <= n:
            out.append(x.rstrip(".;"))
            used += w
    return ". ".join(out)


def short_look(desc: str, n: int) -> str:
    """What tells a character apart at a glance: their outfit/accessory sentences (the sheet shows the face)."""
    sents = _sentences(desc)
    wear = [x for x in sents if re.match(r"(viste|lleva|wears|is wearing)\b", x, re.I)]       # clothes first
    rest = [x for x in sents if x not in wear and _OUTFIT.search(x)]                         # then accessories
    return _pack(wear + rest or sents, n)


def full_look(desc: str, n: int) -> str:
    return _pack(_sentences(desc), n)


# Character sheets all stand facing the camera, and the model copies that stance unless told otherwise.
ACTION_ES = ("Plano cinematográfico en ángulo de tres cuartos, como un fotograma de película: el personaje está en "
             "plena acción, haciendo exactamente lo que dice la escena, con el cuerpo girado hacia lo que mira y expresión viva.",
             "Plano cinematográfico en ángulo de tres cuartos, como un fotograma de película: cada personaje está en plena "
             "acción, haciendo exactamente lo que la escena dice de él, con el cuerpo girado hacia lo que mira y expresión viva.")
ACTION_EN = ("Cinematic three-quarter shot, like a film still: the character is mid-action, doing exactly what the scene "
             "says, body turned toward what they look at, lively expression.",
             "Cinematic three-quarter shot, like a film still: each character is mid-action, doing exactly what the scene "
             "says about them, body turned toward what they look at, lively expression.")


# Animals: without this the model happily makes the dog walk on two legs and hold hands with the kids.
PET_ES = ("{name} es {kind} de verdad, de cuatro patas, a la altura de las rodillas de los niños, con cuerpo, "
          "postura y proporciones de animal real, haciendo lo que dice la escena.")
PET_EN = ("{name} is a real four-legged {kind}, knee-high to the children, with a real animal's body, posture "
          "and proportions, doing what the scene says.")


# Story creatures that aren't saved characters (no sheet): without a word, the model fuses them with a kid
# (a raccoon with Aitana's blouse and glasses).
_CREATURES = {"mapache": "el mapache", "castor": "el castor", "beaver": "beaver", "conejo": "el conejo", "coneja": "la coneja", "buho": "el búho", "zorro": "el zorro",
              "dragon": "el dragón", "mariposa": "la mariposa", "abeja": "la abeja", "ardilla": "la ardilla",
              "raton": "el ratón", "panda": "el panda", "oso": "el oso", "elefante": "el elefante", "leon": "el león",
              "mono": "el mono", "pinguino": "el pingüino", "jirafa": "la jirafa", "pez": "el pez", "pato": "el pato", "gato": "el gato", "pajaro": "el pájaro", "tortuga": "la tortuga",
              "triceratops": "el triceratops", "braquiosaurio": "el braquiosaurio", "velociraptor": "el velociraptor", "tiranosaurio": "el tiranosaurio",
              "brachiosaurus": "brachiosaurus", "t-rex": "t-rex", "tyrannosaurus": "tyrannosaurus",
              "ballena": "la ballena", "delfin": "el delfín", "unicornio": "el unicornio", "criatura": "la criatura",
              "raccoon": "raccoon", "rabbit": "rabbit", "owl": "owl", "fox": "fox", "dragon_en": "dragon",
              "butterfly": "butterfly", "bee": "bee", "squirrel": "squirrel", "creature": "creature"}


WINGED_KINDS = {"mariposa", "abeja", "buho", "pajaro", "dragon", "pato", "butterfly", "bee", "owl"}
SCALY_KINDS = {"triceratops", "braquiosaurio", "velociraptor", "tiranosaurio", "dragon", "tortuga", "pez",
               "brachiosaurus", "t-rex", "tyrannosaurus"}
WINGED_RE = r"\b(volador\w*|alas|alad\w*|flying|wings?|winged)\b"


def _norm_entry(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip().rstrip(" .;").strip()


def _entry_spans(prompt: str, names: list[str]) -> list[tuple[str, int, int]]:
    """(name, start, end) of each "Name: description" in the prompt's Personajes/Characters lines (the description
    part only). Names are tried longest first, so "Aitana PJ" isn't read as "Aitana"."""
    alts = "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))
    out, pos = [], 0
    for line in (prompt or "").split("\n"):
        start, pos = pos, pos + len(line) + 1
        s = line.lstrip()
        label = next((l for l in CHARS if s.startswith(l)), None)
        if not label or not alts:
            continue
        b0 = start + len(line) - len(s) + len(label)
        body = prompt[b0:start + len(line)]
        ms = list(re.finditer(r"(^|[;.])\s*(" + alts + r")\s*:", body))
        for k, m in enumerate(ms):
            end = ms[k + 1].start() + (1 if ms[k + 1].group(1) else 0) if k + 1 < len(ms) else len(body)
            out.append((m.group(2), b0 + m.end(), b0 + end))
    return out


def char_entries(prompt: str, names: list[str]) -> dict[str, str]:
    """{name: description} as written in the prompt's Personajes lines."""
    return {n: _norm_entry(prompt[a:b]) for n, a, b in _entry_spans(prompt, names)}


def set_char_entry(prompt: str, names: list[str], name: str, text: str) -> str:
    """The prompt with `name`'s description in the Personajes lines replaced by text."""
    for n, a, b in _entry_spans(prompt, names):
        if n == name:
            tail = prompt[a:b]
            end = re.search(r"[\s.;]*$", tail).group(0)
            return prompt[:a] + " " + _norm_entry(text) + "." + (";" if ";" in end else "") + (" " if end.endswith(" ") else "") + prompt[b:]
    return prompt


def same_entry(a: str, b: str) -> bool:
    return _norm_entry(a).lower() == _norm_entry(b).lower()


def scene_text(prompt: str) -> str:
    return " ".join(_blocks(prompt)["scene"])


_SHAPED = r"(forma de|figura de|shaped like|in the shape of)\s+(un|una|unos|unas|a|an)?\s*$"


def _shaped_only(w: str, t: str) -> bool:
    """Every mention is "con forma de tortuga" / "turtle-shaped": a thing shaped like the animal, not the animal."""
    ms = list(re.finditer(r"\b" + w + r"(es|s)?\b", t))
    return bool(ms) and all(re.search(_SHAPED, t[:m.start()]) or re.match(r"\s*-?\s*shaped", t[m.end():]) for m in ms)


def _creatures(scene: str, present: list[dict], real: dict | None = None, all_found: bool = False) -> list[str]:
    """Story animals named in the scene (labels like "la tortuga"). real = the page's choices {label: True/False}:
    False = not a real animal here (the line and its reference are left out), True = real even if "con forma de".
    all_found=True lists everything found, choices aside."""
    t = C.P._norm(scene)
    real = real or {}
    pet_kinds = {C.P._norm(m.group(0)) for c in present
                 for m in [re.search(C.ANIMAL_WORDS, C.P._norm(c["description"]))] if m and c["name"] in C.animals(present)}
    out = []
    for word, label in _CREATURES.items():
        w = word.replace("_en", "")
        if re.search(r"\b" + w + r"(es|s)?\b", t) and not any(w in k for k in pet_kinds) and label not in out:
            out.append(label)
    if "el panda" in out and "el oso" in out and re.search(r"\bosos? panda", t):
        out.remove("el oso")                      # "oso panda" is one animal
    for vague in ("la criatura", "creature"):     # "una criatura con cuerpo de zorro" is the fox, not a second animal
        if vague in out and len(out) > 1:
            out.remove(vague)
    if all_found:
        return out
    return [l for l in out if real.get(l, not _shaped_only(C.P._norm(l.split()[-1]), t))]


def creature_is_real(label: str, scene: str, real: dict | None = None) -> bool:
    return (real or {}).get(label, not _shaped_only(C.P._norm(label.split()[-1]), C.P._norm(scene)))


# Where the shorter one's head reaches on the tallest, by height ratio.
_REACH = [(0.95, None, None), (0.90, "a los ojos", "eyes"), (0.85, "a la barbilla", "chin"), (0.78, "al hombro", "shoulder"),
          (0.70, "al pecho", "chest"), (0.0, "a la cintura", "waist")]


def height_line(people: list[dict], es: bool) -> str:
    """Relative heights of the kids in the picture ("la cabeza de Hermes llega al hombro de Aitana"): ages alone don't
    keep a 3-year-old smaller than a 7-year-old."""
    hs = {}
    for c in people:
        h = C.height_cm(c)
        if h and c["name"] not in hs:
            hs[c["name"]] = h
    if len(hs) < 2:
        return ""
    tall = max(hs, key=hs.get)
    clauses = []
    for name, h in sorted(hs.items(), key=lambda kv: -kv[1]):
        if name == tall:
            continue
        r = h / hs[tall]
        for limit, where_es, where_en in _REACH:
            if r >= limit:
                if where_es:
                    clauses.append(f"la cabeza de {name} llega {where_es} de {tall}" if es
                                   else f"{name}'s head reaches {tall}'s {where_en}")
                break
    if not clauses:
        return ""
    return (("Estaturas (respétalas en toda la imagen): " + "; ".join(clauses) + ".") if es
            else ("Heights (keep them in the whole picture): " + "; ".join(clauses) + "."))


def _and_es(xs: list[str]) -> str:
    s = xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " y " + xs[-1]
    return s[0].upper() + s[1:]


def _kind(desc: str, es: bool) -> str:
    m = re.search(C.ANIMAL_WORDS, C.P._norm(desc))
    word = m.group(0) if m else ("animal" if es else "animal")
    if es:
        return ("una " if word.endswith("a") or word.endswith("as") else "un ") + re.sub(r"s$", "", word)
    return re.sub(r"s$", "", word)


def _animal_words(look: str) -> str:
    """'Viste pelaje…' reads as clothing — and clothes make the model draw a person."""
    return re.sub(r"\b(Viste|Lleva puesto|Wears)\b", lambda m: "Tiene" if m.group(0)[0] in "VL" else "Has", look)


def build(prompt: str, chars: list[dict], lang: str,
          groups: list[tuple[list[str], list[Path]]] | None = None, real: dict | None = None) -> str:
    es = lang == "es"
    b = _blocks(prompt)
    present = [c for c in chars if C.mentions(prompt, c["name"])]
    pets = C.animals(present)
    slot = {}
    for k, (names, _) in enumerate(groups or [], 1):
        for n in names:
            slot[C.key(n)] = k
    sheeted = [c for c in present if C.key(c["name"]) in slot]
    plain = [c for c in present if C.key(c["name"]) not in slot]

    scene = list(b["scene"])
    if groups:   # name each reference where it's used: "Aitana (de la imagen 1)"
        for n in sorted((n for names, _ in groups for n in names), key=len, reverse=True):
            tag = f" (de la imagen {slot[C.key(n)]})" if es else f" (from image {slot[C.key(n)]})"
            pat = (C._name_re(n.split()[-1])[:-len(r"(?!\w)")] + r"(es|s)?(?!\w)") if C.is_creature_label(n) else C._name_re(n)
            for i, line in enumerate(scene):
                new = re.sub(pat, lambda m: m.group(0) + tag, line, count=1, flags=re.I)
                if new != line:
                    scene[i] = new
                    break
    others_all = _creatures(" ".join(b["scene"]), present, real)
    ref = C.reference_text(groups, present, lang, with_count=False) if groups else ""
    count = C.reference_text(groups, present, lang, with_count="only") if groups else ""

    def assemble(look_n: int, desc_n: int) -> str:
        style = b["style"][:1]
        if not present and style:   # a landscape: "personajes expresivos" in the style would invite kids in
            style = [re.sub(r",?\s*(personajes expresivos|expressive characters)", "", style[0])]
        parts = style + scene + ([count] if count else []) + b["other"]
        if present:
            people = [c for c in present if c["name"] not in pets]
            n = len({C.key(c["name"]) for c in people})
            if n:
                line = ACTION_ES[n > 1] if es else ACTION_EN[n > 1]
                parts.append(line)
                sizes = height_line(people, es)
                if sizes:
                    parts.append(sizes)
            others = _creatures(" ".join(b["scene"]), present, real)
            winged = bool(re.search(WINGED_RE, C.P._norm(" ".join(scene))))
            if others and n:
                t_scene = C.P._norm(" ".join(scene))
                scaly = all(C.P._norm(o.split()[-1]) in SCALY_KINDS for o in others)
                baby = bool(re.search(r"\b(bebe|cria|baby)s?\b", t_scene))
                mom = bool(re.search(r"\b(mama|madre|mom|mother)\b", t_scene)) or len(others) > 1
                parts.append((f"{_and_es(others)} de la escena {'son animales' if len(others) > 1 else 'es un animal'} de verdad, "
                              f"con su {'piel con escamas visible' if scaly else 'pelaje natural visible'} en todo el cuerpo, como en la naturaleza, "
                              f"separado{'s' if len(others) > 1 else ''} de los niños; "
                              f"{'las colas y las alas son' if winged else 'la cola es'} solo {'de los animales' if len(others) > 1 else 'del animal'}."
                              + ((f" Es una cría diminuta recién salida del huevo, la mitad de alta que los niños"
                                  + ("." if mom else f"; es el único {others[0].split()[-1]} de la escena.")) if baby else ""))
                             if es else
                             (f"The {', '.join(others)} in the scene {'are real animals' if len(others) > 1 else 'is a real animal'}, "
                              f"with {'scaly skin' if scaly else 'natural fur'} showing on the whole body, as in nature, separate from the children; "
                              f"{'tails and wings belong' if winged else 'the tail belongs'} only to the animal{'s' if len(others) > 1 else ''}."
                              + ((" It is a tiny hatchling, half as tall as the children"
                                  + ("." if mom else f"; it is the only {others[0].split()[-1]} in the scene.")) if baby else "")))
            for c in present:
                if c["name"] in pets:
                    parts.append(PET_ES.format(name=c["name"], kind=_kind(c["description"], es)) if es
                                 else PET_EN.format(name=c["name"], kind=_kind(c["description"], es)))
        if ref:
            parts.append(ref)
            for c in sheeted:
                if c.get("clothes_from_text"):   # an outfit with no sheet of its own: face from the sheet, clothes from the words
                    parts.append(f"La imagen de {c['name']} muestra solo su cabeza: dibuja su cuerpo completo con la ropa que "
                                 f"se describe abajo." if es else
                                 f"The image of {c['name']} shows only the head: draw the whole body wearing the clothes "
                                 f"described below.")
            looks = [f"{c['name']}: {_animal_words(full_look(c['description'], look_n)) if c['name'] in pets else short_look(c['description'], look_n)}"
                     for c in sheeted if look_n]
            looks = [l for l in looks if not l.endswith(": ")]
            if looks:
                kids_only = any(c["name"] not in pets for c in sheeted)
                head = (("Para distinguirlos (la ropa es solo de los niños): " if kids_only and (pets or others_all) else "Para distinguirlos: ")
                        if es else ("To tell them apart (the clothes are only the children's): " if kids_only and (pets or others_all)
                                    else "To tell them apart: "))
                parts.append(head + "; ".join(looks) + ".")
        if plain and desc_n:
            label = ("Otros personajes: " if groups else "Personajes: ") if es else ("Other characters: " if groups else "Characters: ")
            parts.append(label + "; ".join(f"{c['name']}: {full_look(c['description'], desc_n)}" for c in plain) + ".")
        parts += b["notext"][:1]
        return "\n".join(p for p in parts if p)

    for look_n, desc_n in ((48, 70), (40, 55), (34, 45), (28, 38), (24, 32), (20, 28), (16, 24), (12, 18), (8, 12), (0, 8), (0, 0)):
        text = assemble(look_n, desc_n)
        if tokens(text) <= BUDGET:
            return text
    return text
