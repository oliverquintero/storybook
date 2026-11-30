"""Split a story into pages and build illustration prompts for each page."""
from __future__ import annotations

import re
import unicodedata

MAX_WORDS = 45   # a page longer than this gets split at sentence boundaries
MIN_WORDS = 12   # a page shorter than this gets merged with the next one

STYLES = {
    "watercolor": {
        "es": "Ilustración de libro de cuentos infantil en acuarela, trazos suaves, colores cálidos y luminosos, papel texturizado, encantador y tierno",
        "en": "Children's storybook watercolor illustration, soft brush strokes, warm luminous colors, textured paper, charming and gentle",
    },
    "pixar": {
        "es": "Ilustración 3D estilo película animada para niños, personajes expresivos, iluminación cinematográfica suave, colores vivos",
        "en": "3D animated family film style illustration, expressive characters, soft cinematic lighting, vivid colors",
    },
    "crayon": {
        "es": "Ilustración infantil con crayones y lápices de colores, textura de papel, trazos visibles, alegre y sencilla",
        "en": "Children's crayon and colored pencil illustration, paper texture, visible strokes, cheerful and simple",
    },
    "gouache": {
        "es": "Ilustración clásica de libro infantil en gouache, formas redondeadas, paleta pastel, composición mágica",
        "en": "Classic picture-book gouache illustration, rounded shapes, pastel palette, magical composition",
    },
    "anime": {
        "es": "Ilustración estilo anime de estudio, fondos pintados a mano, cielos luminosos, atmósfera mágica y cálida",
        "en": "Hand-painted anime film style illustration, painted backgrounds, luminous skies, warm magical atmosphere",
    },
}

NO_TEXT = {
    "es": "Sin texto, sin letras, sin palabras en la imagen.",
    "en": "No text, no letters, no words in the image.",
}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _words(s: str) -> int:
    return len(s.split())


def _sentences(paragraph: str) -> list[str]:
    # Split after . ! ? … (and closing quotes) followed by whitespace.
    parts = re.split(r"(?<=[.!?…])[\"”»']?\s+", paragraph.strip())
    return [p.strip() for p in parts if p.strip()]


def split_story(text: str) -> list[str]:
    """Return a list of page texts. Paragraphs are respected; long ones are split by sentence."""
    text = text.replace("\r\n", "\n").strip()
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n|\n", text)]
    paragraphs = [p for p in paragraphs if p]

    chunks: list[str] = []
    for para in paragraphs:
        if _words(para) <= MAX_WORDS:
            chunks.append(para)
            continue
        cur: list[str] = []
        for sent in _sentences(para):
            if cur and _words(" ".join(cur + [sent])) > MAX_WORDS:
                chunks.append(" ".join(cur))
                cur = []
            cur.append(sent)
        if cur:
            chunks.append(" ".join(cur))

    # Merge tiny chunks into the following one (or the previous one at the end).
    pages: list[str] = []
    carry = ""
    for c in chunks:
        c = (carry + " " + c).strip() if carry else c
        carry = ""
        if _words(c) < MIN_WORDS:
            carry = c
            continue
        pages.append(c)
    if carry:
        if pages and _words(pages[-1] + " " + carry) <= MAX_WORDS + 15:
            pages[-1] = pages[-1] + " " + carry
        else:
            pages.append(carry)
    return pages


IMG_LINE = re.compile(r"^\s*\[\s*(?:imagen|image|picture|dibujo|ilustraci[oó]n|escena|scene)\s*:\s*(.+?)\s*\]\s*$", re.I)
COVER_LINE = re.compile(r"^\s*\[\s*(?:portada|cover)\s*:\s*(.+?)\s*\]\s*$", re.I)
MAX_CAST = 4   # FLUX.2 klein takes up to 4 reference pictures — keep scenes to this many characters


_BARE_COVER = re.compile(r"^\s*\**\s*(portada|cover)\s*\**\s*:\s*(.+?)\s*$", re.I)
_INLINE_IMG = re.compile(r"^(.*?[.!?…»”\"])\s*\**\s*(?:imagen|image|ilustraci[oó]n)\s*\**\s*:\s*(.+?)\s*$", re.I)
_BARE_IMG = re.compile(r"^\s*\**\s*(?:imagen|image|ilustraci[oó]n)\s*\**\s*:\s*(.+?)\s*$", re.I)


def _loose_markers(lines: list[str]) -> list[str]:
    """Also accept the markers without brackets, the way chat apps often return them:
    "Portada: …" on its own line, "Imagen: …" on its own line, or "…end of the page. Imagen: …" inline."""
    out = []
    for l in lines:
        if IMG_LINE.match(l) or COVER_LINE.match(l):
            out.append(l)
            continue
        m = _BARE_COVER.match(l)
        if m:
            out.append(f"[Portada: {m.group(2)}]")
            continue
        m = _BARE_IMG.match(l)
        if m:
            out.append(f"[Imagen: {m.group(1)}]")
            continue
        m = _INLINE_IMG.match(l)
        if m:
            out += [m.group(1), f"[Imagen: {m.group(2)}]"]
            continue
        out.append(l)
    return out


MUSIC_LINE = re.compile(r"^\s*\[?\s*\**\s*(?:m[uú]sica|music)\s*\**\s*:\s*([^\]]+?)\s*\]?\s*$", re.I)


def parse_story(text: str) -> tuple[str | None, list[tuple[str, str | None]]]:
    """Story → (cover scene, [(page text, picture scene)]). See parse_story_full."""
    cover, pages, _ = parse_story_full(text)
    return cover, pages


def parse_story_full(text: str) -> tuple[str | None, list[tuple[str, str | None]], list[str | None]]:
    """Story → (cover scene, [(page text, picture scene)], [music mood per page or None]).

    Plain stories are split automatically (scene None = picture from the page text).
    A story can also say what each picture shows with a line after the page's text:

        Aitana despertó con un ruido extraño en el jardín…
        [Imagen: Aitana en pijama mira por la ventana; Chiwini ladra junto al árbol de mango]

    Then every [Imagen: …] line closes a page (no automatic splitting), and the picture is painted
    from that line — only the characters it names appear. An optional [Portada: …] line sets the cover.
    A "[Música: misterio]" line sets the music mood from the next page on (the first page it applies to
    gets the mood; the music module carries it forward).
    """
    text = (text or "").replace("\r\n", "\n")
    # Text copied from chat apps / markdown sometimes ends every line with "\" (escaped line breaks).
    lines = [re.sub(r"\\+\s*$", "", l) for l in text.split("\n")]
    lines = _loose_markers(lines)
    cover = None
    pages: list[tuple[str, str | None]] = []
    moods: list[str | None] = []
    pending: str | None = None
    if not any(IMG_LINE.match(l) for l in lines):
        buf: list[str] = []

        def flush():
            nonlocal pending
            for k, p in enumerate(split_story("\n".join(buf))):
                pages.append((p, None))
                moods.append(pending if k == 0 else None)
                if k == 0:
                    pending = None
            buf.clear()
        for l in lines:
            m, mu = COVER_LINE.match(l), MUSIC_LINE.match(l)
            if m:
                cover = m.group(1)
            elif mu:
                flush()
                pending = mu.group(1)
            else:
                buf.append(l)
        flush()
        return cover, pages, moods
    buf = []
    for l in lines:
        m, c, mu = IMG_LINE.match(l), COVER_LINE.match(l), MUSIC_LINE.match(l)
        if c:
            cover = c.group(1)
        elif mu:
            pending = mu.group(1)
        elif m:
            page = re.sub(r"\s+", " ", " ".join(buf)).strip()
            buf = []
            if page:
                pages.append((page, m.group(1)))
                moods.append(pending)
                pending = None
            elif pages:                       # two picture lines in a row: keep the last one
                pages[-1] = (pages[-1][0], m.group(1))
        else:
            buf.append(l)
    rest = "\n".join(buf).strip()
    if rest:
        for k, p in enumerate(split_story(rest)):
            pages.append((p, None))
            moods.append(pending if k == 0 else None)
            pending = None
    return cover, pages, moods


def names_hit(t: str, characters: list[dict]) -> list[dict]:
    """Characters named in normalized text `t`. Longer names are matched first and blanked out, so
    "Aitana PJ" counts as Aitana PJ only — not also as Aitana."""
    hit = set()
    for c in sorted(characters, key=lambda c: len(_norm(c["name"])), reverse=True):
        pat = r"\b" + re.escape(_norm(c["name"])) + r"\b"
        if re.search(pat, t):
            hit.add(id(c))
            t = re.sub(pat, " ", t)
    return [c for c in characters if id(c) in hit]


def named_in(scene: str, characters: list[dict]) -> list[dict]:
    """Characters a picture line names (the whole cast for group words like "los cuatro amigos")."""
    t = _norm(scene)
    if re.search(GROUP_WORDS, t):
        return list(characters)
    return names_hit(t, characters)


def parse_characters(text: str) -> list[dict]:
    """Lines like 'Aitana: niña de 9 años, pelo castaño...' -> [{name, description}]."""
    out = []
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        name, desc = line.split(":", 1)
        name, desc = name.strip(" -•*"), desc.strip()
        if name and desc:
            out.append({"name": name, "description": desc})
    return out


GROUP_WORDS = r"\b(amigos|amigas|todos|todas|los cuatro|los tres|juntos|guardianes|friends|together|everyone|all of them)\b"
ENDINGS = r"\s*(continuar[aá]\.*|fin\.?|the end\.?|to be continued\.*)\s*$"


def characters_in(page_text: str, characters: list[dict], fallback: list[dict] | None = None) -> list[dict]:
    """Characters named on this page; the whole cast for group scenes; else the previous page's cast."""
    t = _norm(page_text)
    if re.search(GROUP_WORDS, t):
        return list(characters)
    found = names_hit(t, characters)
    return found or (fallback or list(characters))


def scene_for_image(page_text: str) -> str:
    """Story text without the bits an image model would paint as lettering:
    dialogue dashes/quotes, ¿? ¡! and endings like "Continuará..."."""
    t = re.sub(ENDINGS, "", page_text, flags=re.IGNORECASE).strip() or page_text
    # Drop spoken lines — the model letters anything that reads like a quote.
    t = re.sub(r"[\"“«][^\"”»]*[\"”»]", " ", t)               # "…" and «…»
    parts = re.split(r"[—–]", t)                               # Spanish raya dialogue:
    if len(parts) > 1:                                         # odd segments are speech
        t = " ".join(p for k, p in enumerate(parts) if k % 2 == 0)
    t = re.sub(r"[—–\"“”«»‘’¿¡]", " ", t)
    t = re.sub(r"[?!]+", ".", t)
    t = re.sub(r"\s+([.,;:])", r"\1", t)
    t = re.sub(r"[:;,]\s*\.", ".", t)
    t = re.sub(r"\.(\s*\.)+", ".", t)
    return re.sub(r"\s+", " ", t).strip()


def build_prompt(page_text: str, *, style: str, lang: str, characters: list[dict],
                 previous_chars: list[dict] | None = None, scene: str | None = None) -> str:
    style_txt = STYLES.get(style, STYLES["watercolor"]).get(lang, STYLES["watercolor"]["en"])
    present = named_in(scene, characters) if scene else characters_in(page_text, characters, fallback=previous_chars)
    lines = [style_txt + "."]
    if present:
        label = "Personajes" if lang == "es" else "Characters"
        lines.append(label + ": " + "; ".join(f"{c['name']}: {c['description']}" for c in present) + ".")
    label_scene = "Escena" if lang == "es" else "Scene"
    lines.append(f"{label_scene}: {scene_for_image(scene or page_text)}")
    lines.append(NO_TEXT.get(lang, NO_TEXT["en"]))
    return "\n".join(lines)


def build_cover_prompt(title: str, *, style: str, lang: str, characters: list[dict], scene: str | None = None) -> str:
    style_txt = STYLES.get(style, STYLES["watercolor"]).get(lang, STYLES["watercolor"]["en"])
    # The title itself is left out on purpose: the model would try to letter it (badly).
    # The app overlays the real title on the cover instead.
    if lang == "es":
        head = ("Ilustración de portada: todos los personajes juntos, sonriendo, en una escena mágica e invitadora, "
                "con espacio libre en la parte superior.")
    else:
        head = ("Cover illustration: all the characters together, smiling, in an inviting magical scene, "
                "with open space at the top.")
    if scene:
        characters = named_in(scene, characters)
        head = (f"Ilustración de portada: {scene_for_image(scene)}. Con espacio libre en la parte superior." if lang == "es"
                else f"Cover illustration: {scene_for_image(scene)}. With open space at the top.")
    chars = "; ".join(f"{c['name']}: {c['description']}" for c in characters)
    parts = [style_txt + ".", head]
    if chars:
        parts.append(("Personajes: " if lang == "es" else "Characters: ") + chars + ".")
    parts.append(NO_TEXT.get(lang, NO_TEXT["en"]))
    return "\n".join(parts)
