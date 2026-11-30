"""Storybook — turn a story into an illustrated, narrated video. Everything runs locally.

Run:  ./run.sh   (then open http://127.0.0.1:4810 here, or http://<this-mac>.local:4810 from any device on the
      same Wi-Fi; STORYBOOK_HOST=127.0.0.1 ./run.sh keeps it private to this Mac)
"""
from __future__ import annotations

import json
import queue
import random
import re
import shutil
import threading
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from storybook import cast as C, images, project as PR, voice
from storybook import promptfit as PF
from storybook import openai_images as OI
from storybook import music as M
from storybook import pages as P
from storybook.pages import STYLES
from storybook.video import Slide, build_video, make_end_image

app = FastAPI(title="Storybook")
STATIC = Path(__file__).parent / "static"
PR.PROJECTS.mkdir(exist_ok=True)

# ---------------------------------------------------------------- job worker
JOBS: dict[str, dict] = {}     # project id -> status shown in the UI
Q: "queue.Queue[tuple[str, str, dict]]" = queue.Queue()
STOP: set[str] = set()         # project ids asked to stop (checked between pages)


class Stopped(Exception):
    pass


def _check(pid: str) -> None:
    if pid in STOP:
        raise Stopped()


def _status(pid: str, **kw) -> None:
    st = JOBS.setdefault(pid, {})
    st.update(kw, ts=time.time())


def _versioned(rel: str) -> str:
    stem, ext = rel.rsplit(".", 1)
    return f"{stem}_{int(time.time() * 1000) % 10_000_000}.{ext}"


def audit_page(proj: dict, i: int) -> dict:
    """Listen to a page's narration with Whisper and compare it with the text."""
    s = proj["slides"][i]
    try:
        chk = voice.check_take(s["text"], PR.path(proj["id"]) / s["audio"], proj.get("lang", "es"))
    except Exception as e:
        return {"ok": None, "error": str(e)[:200]}
    ok = bool(chk["ok"]) and (chk.get("extra_tail") or 0) <= 1
    return {"ok": ok, "score": chk["score"], "heard": chk["heard"][:600], "at": time.time()}


def _do_audio(proj: dict, i: int, new_seed: bool = False) -> None:
    """Narrate a page, then check it with Whisper; a recorded voice that says something that isn't in the text is
    re-recorded with another seed (Kokoro voices read the same way every time, so they're only checked)."""
    s = proj["slides"][i]
    recorded = voice.is_recorded(proj["voice"])
    if new_seed or "voice_seed" not in s:
        s["voice_seed"] = random.randint(1, 10_000_000) if (new_seed or recorded) else 7
    tries = 3 if recorded else 1
    for attempt in range(tries):
        rel = _versioned(f"audio/s{i:02d}.wav")
        dur, words = voice.synthesize(s["text"], PR.path(proj["id"]) / rel, voice=proj["voice"], speed=proj["speed"],
                                      lang=proj.get("lang", "es"), seed=s["voice_seed"])
        _replace(proj, i, "audio", rel)
        s["duration"] = round(dur, 2)
        s["words"] = words
        s["audio_stale"] = False
        s["audit"] = audit_page(proj, i)
        if s["audit"].get("ok") is not False or attempt == tries - 1:
            break
        s["voice_seed"] = random.randint(1, 10_000_000)


def _outfit(proj: dict, s: dict, c: dict) -> str | None:
    """Which outfit character c wears on page s: the page's menu ("-" = usual clothes), then "(pijama)" after the
    name in the picture line, then the story's default. None = the usual clothes."""
    if not c.get("outfits"):
        return None
    pick = (s.get("outfits") or {}).get(c["name"], "")
    if pick == "-":
        return None
    for o in ([pick] if pick else []) + [C.tagged_outfit(s.get("prompt", ""), c) or "",
                                          (proj.get("outfits") or {}).get(c["name"], "")]:
        if o and C.outfit_of(c, o):
            return C.outfit_of(c, o)["name"]
    return None


def _page_chars(proj: dict, s: dict) -> list[dict]:
    """The story's characters plus any saved character this page's picture prompt names (typed only in the
    picture prompt, never in the story text) — each one dressed in the outfit it wears on this page."""
    chars = PR.characters(proj)
    have = {C.key(c["name"]) for c in chars}
    extra = [c for c in C.load_people() if C.key(c["name"]) not in have and C.mentions(s.get("prompt", ""), c["name"])]
    out, looks = [], s.get("looks") or {}
    for c in chars + extra:
        o = _outfit(proj, s, c)
        c = C.dress(c, o) if o else c
        out.append(C.page_look(c, looks[c["name"]]) if looks.get(c["name"]) else c)
    return out


def _entry_names(proj: dict, s: dict) -> list[str]:
    return list({c["name"] for c in PR.characters(proj) + C.load_people()})


def _track_looks(proj: dict, s: dict, old_prompt: str) -> None:
    """The picture prompt was edited: a character whose "Name: description" in the Personajes line changed now
    looks that way on this page only (s["looks"]); written back to the usual description, it goes back to normal."""
    names = _entry_names(proj, s)
    before, after = PF.char_entries(old_prompt, names), PF.char_entries(s["prompt"], names)
    looks = dict(s.get("looks") or {})
    usual = {c["name"]: c["description"] for c in _page_chars(proj, {**s, "looks": {}})}
    for n, text in after.items():
        if n in before and PF.same_entry(before[n], text):
            continue                                    # untouched
        if n in usual and PF.same_entry(usual[n], text):
            looks.pop(n, None)
        else:
            looks[n] = text
    for n in list(looks):
        if n not in after:                              # its entry was deleted
            looks.pop(n)
    if looks:
        s["looks"] = looks
    else:
        s.pop("looks", None)


def _outfits_now(proj: dict) -> list[dict]:
    """Per page: character → outfit worn (to see which pages a change touches)."""
    out = []
    for s in proj["slides"]:
        chars = [c for c in PR.characters(proj) + C.load_people() if c.get("outfits") and C.mentions(s.get("prompt", ""), c["name"])]
        out.append({c["name"]: _outfit(proj, s, c) for c in chars})
    return out


def _mark_outfit_changes(proj: dict, before: list[dict]) -> None:
    for s, b, a in zip(proj["slides"], before, _outfits_now(proj)):
        if b != a and s.get("image"):
            s["image_stale"] = True
            proj["video_stale"] = True


def _mark_outfit_stale(name: str, outfit: str) -> None:
    """An outfit's clothes or sheet changed: every page (any story) where that character wears it needs repainting."""
    for f in PR.PROJECTS.glob("*/project.json"):
        def mark(p):
            for s in p["slides"]:
                c = next((c for c in C.load_people() if c["name"] == name), None)
                if c and s.get("image") and C.mentions(s.get("prompt", ""), name) and \
                        C.key(_outfit(p, s, c) or "") == C.key(outfit):
                    s["image_stale"] = True
                    p["video_stale"] = True
        _edit_now_and_during_job(f.parent.name, mark)


def _do_image(proj: dict, i: int, new_seed: bool = False, as_option: bool = False) -> None:
    """Paint page i. as_option: add the picture to the page's options instead of replacing its picture
    (the current picture stays until the user picks another one)."""
    s = proj["slides"][i]
    if new_seed or as_option:
        s["seed"] = random.randint(1000, 999999)
    rel = _versioned(f"img/s{i:02d}{'_opt' if as_option else ''}.png")
    prompt, refs = s["prompt"], []
    names: list[str] = []
    chars = _page_chars(proj, s)
    groups = None
    use_openai = proj.get("painter") == "openai"
    max_refs = OI.MAX_REFS if use_openai else images.MAX_REFS
    if _refs_usable(proj):
        groups, names = _plan_refs(proj, s, chars, max_refs)
        groups = groups or None
        refs = [ps[0] if len(ps) == 1 else ps for _, ps in groups] if groups else []
    # scene first, short descriptions, under the models' 512-token limit
    prompt = PF.build(C.strip_outfit_tags(s["prompt"], chars), chars, proj.get("lang", "es"), groups, s.get("animals"))
    scales = _ref_scales(groups, chars) if groups else None
    if use_openai:
        res = OI.generate(prompt, PR.path(proj["id"]) / rel, orientation=proj["orientation"], refs=refs,
                          quality=proj.get("openai_quality", "medium"), scales=scales)
        s["painter"], s["usd"] = "openai", res["usd"]
        proj["openai_usd"] = round(proj.get("openai_usd", 0) + res["usd"], 4)
    else:
        s["painter"] = images.generate(prompt, PR.path(proj["id"]) / rel, seed=s["seed"],
                                       orientation=proj["orientation"], refs=refs, scales=scales)
    s["refs"] = names
    s["painted_prompt"] = prompt   # what the model actually got (for checking)
    hist = s.setdefault("options", [])     # every version of this page's picture, oldest first
    if s.get("image") and s["image"] not in hist:
        hist.insert(0, s["image"])
    hist.append(rel)
    if as_option and s.get("image"):
        return                              # keep the current picture; the user picks later
    s["image"], s["image_stale"] = rel, False


def _edit_refs(proj: dict, refs: list) -> list[tuple[str, Path]]:
    """Extra references for an edit: [{"name": saved character}] or [{"file": "refs/x.png", "label": "el castillo"}]."""
    out, d = [], PR.path(proj["id"])
    for r in refs or []:
        if r.get("name"):
            p = C.sheet(r["name"])
            if p:
                out.append((r["name"].replace("::", " (") + (")" if "::" in r["name"] else ""), p))
        elif r.get("file") and re.fullmatch(r"refs/[a-z0-9-]+\.png", r["file"]) and (d / r["file"]).exists():
            out.append(((r.get("label") or "the reference").strip()[:60], d / r["file"]))
    return out


def _do_edit(proj: dict, i: int, instruction: str, src: str, refs: list | None = None) -> None:
    """One edited version of page i's picture `src`, added to the page's history (the picture in use stays)."""
    s = proj["slides"][i]
    rel = _versioned(f"img/s{i:02d}_edit.png")
    d = PR.path(proj["id"])
    extra = _edit_refs(proj, refs)
    if proj.get("painter") == "openai" and OI.available():
        res = OI.edit(d / src, instruction, d / rel, orientation=proj["orientation"],
                      quality=proj.get("openai_quality", "medium"), refs=extra)
        proj["openai_usd"] = round(proj.get("openai_usd", 0) + res["usd"], 4)
    else:
        images.edit(d / src, instruction, d / rel, seed=random.randint(1000, 999999), orientation=proj["orientation"],
                    refs=extra)
    hist = s.setdefault("options", [])
    if s.get("image") and s["image"] not in hist:
        hist.insert(0, s["image"])
    hist.append(rel)
    s.setdefault("edits", {})[rel] = instruction + (" (with " + ", ".join(l for l, _ in extra) + ")" if extra else "")
    if not s.get("image"):
        s["image"] = rel


def _refs_usable(proj: dict) -> bool:
    return proj.get("use_sheets", True) and (proj.get("painter") == "openai" or images.klein_available())


def _max_refs(proj: dict) -> int:
    return OI.MAX_REFS if proj.get("painter") == "openai" else images.MAX_REFS


def _plan_refs(proj: dict, s: dict, chars: list[dict], max_refs: int, paint: bool = True) -> tuple[list, list[str]]:
    """The reference images for one page: sheets of the characters its prompt names, painted references of its
    story animals, then the page's own edits (s["ref_edit"]: "off" = labels left out, "add" = saved characters
    added, "files" = pictures uploaded for this page). paint=False only predicts (doesn't paint missing animals)."""
    edit = s.get("ref_edit") or {}
    off = {C.P._norm(x) for x in edit.get("off", [])}
    found = [(n, p) for n, p in C.refs_for(s["prompt"], chars) if C.P._norm(n) not in off]
    have = {C.key(n) for n, _ in found}
    for n in edit.get("add", []):
        p = C.sheet(n)
        if p and C.key(n) not in have:
            found.append((n, p))
            have.add(C.key(n))
    d = PR.path(proj["id"])
    uploads = [(f["label"], d / f["file"]) for f in edit.get("files", []) if (d / f["file"]).exists()]
    if not found and not uploads:
        return [], []          # no characters with sheets: painted from the words alone (Z-Image locally)
    room = max(1, max_refs - len(uploads))
    groups = C.plan_refs(found, room, C.animals(chars)) if found else []
    names = [C.key(n) for n, _ in found]
    # Story animals without a sheet (a raccoon, a flying fox) get a painted reference of their own:
    # without one, the model dresses them in a kid's clothes or gives a kid their tail.
    present = [c for c in chars if C.mentions(s["prompt"], c["name"])]
    scene = PF.scene_text(s["prompt"])
    for label in PF._creatures(scene, present, s.get("animals")):
        if C.P._norm(label) in off:
            continue
        if len(groups) >= room:
            break
        if _creature_path(proj, label, scene) in {p for _, ps in groups for p in ps}:
            continue           # "el dragón" and "dragon" both found: one picture is enough
        groups.append(([label], [_creature_ref(proj, label, scene) if paint else _creature_path(proj, label, scene)]))
        names.append(label)
    # Image order = order of appearance in the scene: when the scene opens with "Una criatura…" and image 1
    # is Sarita, the model hands Sarita's clothes to the creature.
    groups = _scene_order(groups, scene)
    for label, p in uploads[:max_refs - len(groups)]:
        groups.append(([label], [p]))
        names.append(label)
    return groups, names


def _ref_scales(groups: list, chars: list[dict]) -> list | None:
    """Per reference: the character's height ÷ the tallest character in the picture (a list for a lineup), so the
    references show a 3-year-old smaller than a 7-year-old. None where a height isn't known (animals, story creatures)."""
    h = {C.key(c["name"]): C.height_cm(c) for c in chars}
    heights = [h.get(C.key(n)) for names, _ in groups for n in names]
    tall = max([x for x in heights if x], default=None)
    if not tall or sum(1 for x in heights if x) < 2:
        return None

    def sc(n):
        x = h.get(C.key(n))
        return round(x / tall, 3) if x else None
    return [[sc(n) for n in names] if len(ps) > 1 else sc(names[0]) for names, ps in groups]


def _scene_order(groups: list, scene: str) -> list:
    t = C.P._norm(scene)

    def first(g):
        if len(g[0]) > 1:
            return 10 ** 6                      # the lineup of the rest stays last
        n = g[0][0]
        pat = C._name_re(n.split()[-1]) if C.is_creature_label(n) else C._name_re(n)
        m = re.search(pat.replace(r"(?!\w)", r"(es|s)?(?!\w)"), t, flags=re.I)
        return m.start() if m else 10 ** 5
    return sorted(groups, key=first)


_REF_LOCK = threading.Lock()


def _creature_ref(proj: dict, label: str, scene: str) -> Path:
    """One reference picture per story animal (cached in the project), painted alone on white."""
    with _REF_LOCK:
        return _creature_ref_locked(proj, label, scene)


def _creature_path(proj: dict, label: str, scene: str) -> Path:
    word = label.split()[-1]
    winged = bool(re.search(PF.WINGED_RE, C.P._norm(scene))) and C.P._norm(word) not in PF.WINGED_KINDS
    w, t = C.P._norm(word), C.P._norm(scene)
    baby = bool(re.search(r"\b(bebe|cria|baby)s?\s+(de\s+)?" + w, t) or re.search(r"\b" + w + r"\s+bebe", t))
    return PR.path(proj["id"]) / "creatures" / f"{C.key(word)}{'-bebe' if baby else ''}{'-alado' if winged else ''}.png"


def _creature_ref_locked(proj: dict, label: str, scene: str) -> Path:
    word = label.split()[-1]
    w = C.P._norm(word)
    t = C.P._norm(scene)
    winged = bool(re.search(PF.WINGED_RE, t)) and w not in PF.WINGED_KINDS
    baby = bool(re.search(r"\b(bebe|cria|baby)s?\s+(de\s+)?" + w, t) or re.search(r"\b" + w + r"\s+bebe", t))
    path = _creature_path(proj, label, scene)
    if not path.exists():
        es = proj.get("lang", "es") == "es"
        scaly = C.P._norm(word) in PF.SCALY_KINDS
        small = bool(re.search(r"\b(pequen\w*|little|small)\s+" + w, t))
        # "pequeño dragón" → a little friendly one; "de verdad" made a big toothy beast for a little crying dragon
        what = ((f"Un bebé {word} recién nacido, pequeño y tierno, de cabeza grande" if baby else
                 f"Un pequeño {word} tierno y simpático, de cabeza redonda y ojos grandes y expresivos" if small else
                 f"{label[0].upper()}{label[1:]} de verdad") + (', con alas de plumas en la espalda' if winged else '') if es
                else (f"A newborn baby {word}, small and cute, with a big head" if baby else
                      f"A little, cute and friendly {word} with a round head and big expressive eyes" if small else
                      f"A real {word}") + (' with feathered wings on its back' if winged else ''))
        if w == "dragon":   # a cute "pequeño dragón" came out wingless, then couldn't "extender sus alas"
            what += ", con dos alas pequeñas en la espalda" if es else ", with two small wings on its back"
        prompt = (f"Render 3D de película animada estilo Pixar, volumen realista, iluminación suave de estudio, texturas detalladas. {what}, de cuerpo entero, "
                  f"visto de tres cuartos, el único ser en la imagen, centrado sobre un fondo blanco liso. "
                  f"{'Piel natural con escamas' if scaly else 'Pelaje natural'} visible en todo el cuerpo, sin ropa ni accesorios." if es else
                  f"Pixar-style 3D animated movie render, realistic volume, soft studio lighting, detailed textures. {what}, full body, three-quarter view, "
                  f"the only creature in the picture, centered on a plain white background. Natural {'scaly skin' if scaly else 'fur'} on the whole body, "
                  f"no clothes or accessories.")
        if proj.get("painter") == "openai" and OI.available():
            # Same painter as the pages: same look, and it honours "pequeño" (a local "dragón de verdad" came out
            # as a big toothy beast for a little crying dragon). Also keeps the local model out of memory.
            small = bool(re.search(r"\b(pequen\w*|little|small)\s+" + w, t))
            what = (f"Un {'pequeño ' if small else ''}{word} {'tierno y simpático, ' if small else ''}"
                    f"de cabeza redonda y ojos grandes y expresivos" if es and not baby else
                    f"A {'little, cute and friendly ' if small else ''}{word} with a round head and big expressive eyes"
                    if not baby else what)
            prompt = (f"Ilustración 3D estilo película animada para niños, colores vivos. {what}, de cuerpo entero, visto de tres "
                      f"cuartos, el único ser en la imagen, centrado sobre un fondo blanco liso. Sin ropa ni accesorios." if es else
                      f"3D animated kids' movie illustration, vivid colors. {what}, full body, three-quarter view, the only "
                      f"creature in the picture, centered on a plain white background. No clothes or accessories.")
            res = OI.generate(prompt, path, orientation="landscape")
            proj["openai_usd"] = round(proj.get("openai_usd", 0) + res["usd"], 4)
        else:
            images.generate(prompt, path, seed=4242, orientation="landscape")
    return path


def _replace(proj: dict, i: int, key: str, rel: str) -> None:
    old = proj["slides"][i].get(key)
    proj["slides"][i][key] = rel
    if old and old != rel and old not in proj["slides"][i].get("options", []):   # options are kept until cleared
        (PR.path(proj["id"]) / old).unlink(missing_ok=True)


def _do_video(proj: dict) -> None:
    d = PR.path(proj["id"])
    slides = []
    for n, s in enumerate(proj["slides"]):
        if not s.get("image"):
            raise RuntimeError("Some pages have no picture yet.")
        slides.append(Slide(image=d / s["image"], audio=d / s["audio"] if s.get("audio") else None,
                            caption=s["text"], kind=s["kind"],
                            words=s.get("words") or (  # narrated before word timings existed: estimate
                                [list(t) for t in voice._proportional(s["text"].split(), 0.05, s["duration"] - 0.1)]
                                if s.get("duration") else None),
                            page_no=n if s["kind"] == "page" else None))
    last_img = d / proj["slides"][-1]["image"]
    slides.append(Slide(image=make_end_image(last_img, d / "img" / "end.png"), audio=None,
                        caption=PR.end_text(proj), kind="end"))
    out = d / "final.mp4"
    build_video(slides, out, orientation=proj["orientation"], captions=proj["captions"],
                read_along=proj.get("read_along", True),
                characters=PR.characters(proj),
                **_music_args(proj),
                progress=lambda a, b: _status(proj["id"], stage="video", done=a, total=b,
                                              message=f"Building video — page {a} of {b}"))
    proj["video"] = f"final.mp4?v={int(time.time())}"
    proj["video_stale"] = False


def music_mode(proj: dict) -> str:
    return proj.get("music_mode") or ("file" if proj.get("music") else
                                      ("auto" if M.library() or MUSIC_PY.exists() else "off"))


def music_sections(proj: dict) -> list[dict]:
    secs = M.choose_tracks(M.sections(proj["slides"]), proj.get("music_pins"))
    names = {t["id"]: t["name"] for t in M.library()}
    for sec in secs:
        sec["track_name"] = names.get(sec.get("track"))
    return secs


def _music_args(proj: dict) -> dict:
    mode, d = music_mode(proj), PR.path(proj["id"])
    vol = float(proj.get("music_volume", 0.6))
    if mode == "file" and proj.get("music"):
        return {"music": d / proj["music"], "music_volume": vol}
    if mode == "one" and proj.get("music_track"):
        return {"music": M.track_path(proj["music_track"]), "music_volume": vol}
    if mode == "auto":
        plan = [(sec["start"], sec["end"], M.track_path(sec["track"])) for sec in music_sections(proj) if sec.get("track")]
        if plan:
            return {"music_plan": plan, "music_volume": vol}
    return {"music": None}


_SAVE = threading.Lock()


def _merge(proj: dict, before: dict, after: dict) -> None:
    """Copy into proj only what one worker changed (its keys), so two workers on one story don't undo each other."""
    for k, v in after.items():
        if k != "slides" and before.get(k) != v:
            proj[k] = v
    for i, (b, a) in enumerate(zip(before["slides"], after["slides"])):
        for k, v in a.items():
            if b.get(k) != v:
                proj["slides"][i][k] = v


def _isolated(proj: dict, work) -> None:
    """Run work(copy) on a private copy of the story, then merge its changes back and save."""
    with _SAVE:
        before = json.loads(json.dumps(proj))
    after = json.loads(json.dumps(before))
    work(after)
    with _SAVE:
        _merge(proj, before, after)
        PR.save(proj)


class _Painter(threading.Thread):
    """OpenAI pictures while this Mac records the narration: the two don't share anything but the story file."""

    def __init__(self, pid: str, proj: dict):
        super().__init__(daemon=True)
        self.pid, self.proj, self.error = pid, proj, None
        self.todo = [i for i, s in enumerate(proj["slides"]) if not s.get("image") or s.get("image_stale")]
        self.done = 0

    def run(self):
        try:
            for i in self.todo:
                _check(self.pid)
                _isolated(self.proj, lambda p, i=i: _do_image(p, i))
                self.done += 1
        except Exception as e:      # Stopped included: the voice loop sees STOP itself
            self.error = e


OPENAI_AT_ONCE = 3     # pictures OpenAI paints side by side in a batch repaint


def _repaint_many(pid: str, proj: dict, pages: list[int], count: int = 1) -> None:
    """Paint `count` new versions of each chosen page (new seeds). count 1 replaces the picture; more keeps the current
    one and adds the versions to the page's history to choose from. OpenAI pages go a few at a time (painted remotely);
    local ones one by one (one model on this Mac)."""
    pages = [i for i in dict.fromkeys(pages) if 0 <= i < len(proj["slides"])]
    total, done = len(pages) * count, [0]
    keep = count > 1

    def paint(p, i):
        for _ in range(count):
            _check(pid)
            _do_image(p, i, new_seed=True, as_option=keep)

    def show():
        _status(pid, state="running", stage="images", done=done[0], total=total,
                message=f"Painting {total} picture{'s' if total != 1 else ''} — {done[0]} done")

    show()
    if proj.get("painter") == "openai" and OI.available():
        todo = list(pages)
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker():
            while True:
                with lock:
                    if not todo or errors or pid in STOP:
                        return
                    i = todo.pop(0)
                try:
                    _isolated(proj, lambda p, i=i: paint(p, i))
                except Exception as e:
                    errors.append(e)
                    return
                with lock:
                    done[0] += count
                    show()
        threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(OPENAI_AT_ONCE, total))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        _check(pid)
        if errors:
            raise errors[0]
    else:
        for i in pages:
            for _ in range(count):
                _check(pid)
                _do_image(proj, i, new_seed=True, as_option=keep)
                done[0] += 1
                PR.save(proj)
                show()
    proj["video_stale"] = True


def _run_job(pid: str, action: str, args: dict) -> None:
    proj = PR.load(pid)
    n = len(proj["slides"])
    if action in ("generate", "audio_all"):
        painter = None
        if action == "generate" and proj.get("painter") == "openai" and OI.available():
            painter = _Painter(pid, proj)
            painter.start()

        def pics() -> str:
            return f" · pictures {painter.done} of {len(painter.todo)}" if painter and painter.todo else ""
        todo = [i for i, s in enumerate(proj["slides"]) if not s.get("audio") or s.get("audio_stale")]
        try:
            for k, i in enumerate(todo, 1):
                _check(pid)
                _status(pid, state="running", stage="voice", done=k - 1, total=len(todo),
                        message=f"Narrating page {k} of {len(todo)}{pics()}")
                if painter:
                    _isolated(proj, lambda p, i=i: _do_audio(p, i))
                else:
                    _do_audio(proj, i)
                    PR.save(proj)
        finally:
            if painter and painter.is_alive() and pid in STOP:
                painter.join()
        if painter:
            while painter.is_alive():
                _status(pid, state="running", stage="images", done=painter.done, total=len(painter.todo),
                        message=f"Painting picture {painter.done + 1} of {len(painter.todo)} (OpenAI)")
                painter.join(timeout=2)
            if painter.error:
                raise painter.error
    if action == "generate":
        voice.unload()    # free the recorded-voice engine before the picture model loads
        todo = [i for i, s in enumerate(proj["slides"]) if not s.get("image") or s.get("image_stale")]
        for k, i in enumerate(todo, 1):
            _check(pid)
            _status(pid, state="running", stage="images", done=k - 1, total=len(todo),
                    message=f"Painting picture {k} of {len(todo)}" + (" (loading model…)" if k == 1 else ""))
            _do_image(proj, i)
            PR.save(proj)
        _check(pid)
        _compose_missing(proj)
        _check(pid)
        _status(pid, state="running", stage="video", done=0, total=n + 1, message="Building video…")
        _do_video(proj)
    elif action == "images":
        _repaint_many(pid, proj, args["pages"], args.get("count", 1))
        if args.get("rebuild_video") and all(sl.get("image") for sl in proj["slides"]):
            _check(pid)
            _compose_missing(proj)
            _check(pid)
            _status(pid, state="running", stage="video", done=0, total=n + 1, message="Building video…")
            _do_video(proj)
    elif action == "options":
        pages, count = args["pages"], args["count"]
        total, done = len(pages) * count, 0
        for i in pages:
            for k in range(count):
                _check(pid)
                _status(pid, state="running", stage="images", done=done, total=total,
                        message=f"Painting options — page {i}, option {k + 1} of {count} ({done} of {total} done)")
                _do_image(proj, i, as_option=True)
                PR.save(proj)
                done += 1
    elif action == "edit":
        i, count = args["i"], args["count"]
        for k in range(count):
            _check(pid)
            _status(pid, state="running", stage="images", done=k, total=count,
                    message=f"Editing page {i} — version {k + 1} of {count}" + (" (loading model…)" if k == 0 else ""))
            _do_edit(proj, i, args["instruction"], args["src"], args.get("refs"))
            PR.save(proj)
    elif action == "image":
        i = args["i"]
        _status(pid, state="running", stage="images", done=0, total=1, message=f"Repainting page {i}")
        _do_image(proj, i, new_seed=args.get("new_seed", True))
        proj["video_stale"] = True
    elif action == "audio":
        i = args["i"]
        _status(pid, state="running", stage="voice", done=0, total=1, message=f"Re-narrating page {i}")
        _do_audio(proj, i, new_seed=True)
        proj["video_stale"] = True
    elif action == "audit":
        todo = [i for i, s in enumerate(proj["slides"]) if s.get("audio")]
        fixed = 0
        for k, i in enumerate(todo, 1):
            _check(pid)
            _status(pid, state="running", stage="voice", done=k - 1, total=len(todo),
                    message=f"Checking narration — page {k} of {len(todo)}" + (f" ({fixed} re-narrated)" if fixed else ""))
            proj["slides"][i]["audit"] = audit_page(proj, i)
            if proj["slides"][i]["audit"].get("ok") is False and voice.is_recorded(proj["voice"]):
                _status(pid, state="running", stage="voice", done=k - 1, total=len(todo),
                        message=f"Page {i} said something that isn't in the text — re-narrating it")
                _do_audio(proj, i, new_seed=True)
                fixed += 1
                proj["video_stale"] = True
            PR.save(proj)
        bad = [i for i in todo if proj["slides"][i].get("audit", {}).get("ok") is False]
        _status(pid, state="running", stage="voice", done=len(todo), total=len(todo),
                message=f"Checked {len(todo)} pages" + (f", re-narrated {fixed}" if fixed else "") +
                        (f" — still different: {', '.join(map(str, bad))}" if bad else ""))
    elif action == "video":
        _compose_missing(proj)
        _check(pid)
        _status(pid, state="running", stage="video", done=0, total=n + 1, message="Building video…")
        _do_video(proj)
    PR.save(proj)


def _worker() -> None:
    while True:
        pid, action, args = Q.get()
        try:
            if action == "music":
                _run_music_job(args)
                continue
            _run_job(pid, action, args)
            _status(pid, state="done", stage=action,
                    message=(JOBS.get(pid) or {}).get("message", "Done") if action == "audit" else "Done")
        except Stopped:
            _status(pid, state="stopped", message="Paused. Everything finished so far is kept — press ▶ Continue to pick up where it stopped.")
        except Exception as e:
            traceback.print_exc()
            _status(pid, state="error", message=str(e)[:600])
        finally:
            PR.clear_overrides(pid)
            if Q.empty():
                images.unload()   # give the ~10 GB back when nothing else is queued
                voice.unload()
            Q.task_done()


threading.Thread(target=_worker, daemon=True).start()


def _enqueue(pid: str, action: str, **args) -> dict:
    PR.load(pid)  # 404s early on bad id
    STOP.discard(pid)
    _status(pid, state="queued", stage=action, done=0, total=0, message="Waiting in line…", error=None, stopping=False)
    Q.put((pid, action, args))
    return {"ok": True}


def _get(pid: str) -> dict:
    try:
        return PR.load(pid)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "Story not found")


# ---------------------------------------------------------------- API
@app.get("/api/options")
def options():
    return {"voices": voice.voice_options(), "recorded_voices": voice.cb_available(),
            "styles": list(STYLES.keys()),
            "default_characters": "", "openai": OI.status(), "openai_qualities": OI.QUALITIES}


@app.get("/api/jobs")
def list_jobs():
    """Jobs to show in the floating progress card: running or waiting, plus ones that just ended."""
    now, out = time.time(), []
    for pid, j in list(JOBS.items()):
        st = j.get("state")
        recent = now - j.get("ts", 0) < (600 if st == "error" else 20)
        if st in ("queued", "running") or (st in ("done", "stopped", "error") and recent):
            try:
                title = PR.load(pid)["title"]
            except Exception:
                title = pid
            out.append({"pid": pid, "title": title, **j})
    return sorted(out, key=lambda j: (j.get("state") not in ("running",), j.get("ts", 0)))


@app.get("/api/settings")
def get_settings():
    return {"openai": OI.status()}


@app.put("/api/settings")
def put_settings(data: dict):
    if "openai_key" in data:
        try:
            OI.set_key(data["openai_key"])
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:
            raise HTTPException(502, f"Couldn't reach OpenAI to check the key: {e}")
    return {"openai": OI.status()}


SAMPLES = Path(__file__).parent / "samples"
SAMPLE_TEXT = {
    "e": "Había una vez una niña muy valiente que encontró una puerta mágica escondida en el jardín.",
    "a": "Once upon a time, a brave little girl found a magic door hidden in the garden.",
    "b": "Once upon a time, a brave little girl found a magic door hidden in the garden.",
}


_sample_lock = threading.Lock()


@app.get("/api/voices/{vid}/sample")
def voice_sample(vid: str, speed: float = 0.92, lang: str = "es"):
    """A short demo of one voice at one speed (made once, then cached)."""
    speed = round(min(1.2, max(0.7, speed)), 2)
    if vid.startswith("cb:"):
        ref = voice.voice_ref(vid)
        if ref is None:
            raise HTTPException(404, "Unknown voice")
        code = "e" if lang == "es" else "a"
        stamp = int(ref.stat().st_mtime)
    elif vid in voice.VOICES:
        code, stamp = voice.VOICES[vid][1], 0
    else:
        raise HTTPException(404, "Unknown voice")
    out = SAMPLES / f"{vid.replace(':', '_')}_{speed:.2f}_{code}_{stamp}.wav"
    with _sample_lock:
        if not out.exists():
            voice.synthesize(SAMPLE_TEXT[code], out, voice=vid, speed=speed, lang="es" if code == "e" else "en")
    return FileResponse(out, media_type="audio/wav")


@app.get("/api/voices")
def list_voices():
    return {"voices": voice.custom_voices(), "available": voice.cb_available()}


@app.post("/api/voices")
async def upload_voice(file: UploadFile, name: str = ""):
    if not name.strip():
        raise HTTPException(400, "Give the voice a name.")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="sb_voice_") as td:
        src = Path(td) / ("in" + Path(file.filename or "rec.wav").suffix.lower())
        src.write_bytes(await file.read())
        try:
            v = voice.add_voice(name, src)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:
            raise HTTPException(400, "I couldn't read that file — use a WAV, MP3 or M4A recording.")
    return {**list_voices(), "added": v}


@app.delete("/api/voices/{vid}")
def remove_voice(vid: str):
    voice.delete_voice(vid)
    return list_voices()


@app.get("/api/projects")
def list_projects():
    return PR.list_all()


@app.post("/api/projects")
def create_project(data: dict):
    if not data.get("story", "").strip():
        raise HTTPException(400, "Paste a story first.")
    return PR.create(data)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    proj = _get(pid)
    proj["job"] = JOBS.get(pid)
    proj["music_mode"] = music_mode(proj)
    proj["music_sections"] = music_sections(proj) if proj["music_mode"] == "auto" else []
    proj["music_missing"] = missing_moods(proj) if MUSIC_PY.exists() else []
    proj["music_composer"] = MUSIC_PY.exists()
    return proj


@app.put("/api/projects/{pid}")
def update_project(pid: str, data: dict):
    proj = _get(pid)
    voice_changed = any(k in data and data[k] != proj.get(k) for k in ("voice", "speed"))
    for k in ("title", "voice", "speed", "captions", "read_along", "end_text", "characters", "style", "use_sheets",
              "music_mode", "music_track", "music_volume", "music_pins", "compose_missing",
              "painter", "openai_quality"):
        if k in data:
            proj[k] = data[k]
    if "outfits" in data:
        before = _outfits_now(proj)
        proj["outfits"] = {k: v for k, v in (data["outfits"] or {}).items() if v}
        _mark_outfit_changes(proj, before)
    for i, upd in enumerate(data.get("slides") or []):
        if i >= len(proj["slides"]):
            break
        s = proj["slides"][i]
        if "text" in upd and upd["text"] != s["text"]:
            s["text"], s["audio_stale"] = upd["text"], True
        if "prompt" in upd and upd["prompt"] != s["prompt"]:
            old = s["prompt"]
            s["prompt"], s["image_stale"] = upd["prompt"], True
            _track_looks(proj, s, old)
        if "mood_manual" in upd:
            s["mood_manual"] = M.mood_key(upd["mood_manual"]) if upd["mood_manual"] else None
    if voice_changed:
        for s in proj["slides"]:
            s["audio_stale"] = True
    proj["video_stale"] = True
    PR.save(proj)
    return get_project(pid)


@app.post("/api/projects/{pid}/resplit")
def resplit(pid: str, data: dict):
    """Re-split the story (optionally with new text/style/characters) — clears pictures and audio."""
    proj = _get(pid)
    for k in ("story", "title", "style", "characters", "lang", "orientation"):
        if k in data:
            proj[k] = data[k]
    d = PR.path(pid)
    for sub in ("img", "audio"):
        shutil.rmtree(d / sub, ignore_errors=True)
    proj["slides"] = PR.build_slides(proj)
    proj["video"] = None
    return PR.save(proj)


@app.post("/api/projects/{pid}/stop")
def stop(pid: str):
    """Stop this story's work: drop what's waiting, and stop the running job after the current page."""
    STOP.add(pid)
    with Q.mutex:
        kept = [j for j in Q.queue if j[0] != pid]
        dropped = len(Q.queue) - len(kept)
        Q.queue.clear()
        Q.queue.extend(kept)
        Q.unfinished_tasks -= dropped
    st = JOBS.get(pid) or {}
    if st.get("state") == "queued":
        _status(pid, state="stopped", message="Paused before it started.")
    elif st.get("state") == "running":
        _status(pid, stopping=True, message=(st.get("message") or "Working") + " — pausing after this one…")
    return {"ok": True}


@app.post("/api/projects/{pid}/audit")
def audit(pid: str):
    return _enqueue(pid, "audit")


@app.post("/api/projects/{pid}/generate")
def generate(pid: str):
    return _enqueue(pid, "generate")


@app.post("/api/projects/{pid}/slides/{i}/image")
def regen_image(pid: str, i: int, data: dict | None = None):
    if not 0 <= i < len(_get(pid)["slides"]):
        raise HTTPException(404)
    return _enqueue(pid, "image", i=i, new_seed=(data or {}).get("new_seed", True))


@app.post("/api/projects/{pid}/repaint")
def repaint_many(pid: str, data: dict):
    n = len(_get(pid)["slides"])
    pages = sorted({int(i) for i in (data.get("pages") or []) if 0 <= int(i) < n})
    if not pages:
        raise HTTPException(400, "Choose at least one picture.")
    count = max(1, min(MAX_OPTIONS, int(data.get("count") or 1)))
    return _enqueue(pid, "images", pages=pages, count=count,
                    rebuild_video=bool(data.get("rebuild_video")) and count == 1)


MAX_OPTIONS = 10


@app.post("/api/projects/{pid}/slides/{i}/edit")
def edit_picture(pid: str, i: int, data: dict):
    """{"instruction": "quita el perro de la derecha", "count": 3, "file": version to edit (default: the one in use)}"""
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    s = proj["slides"][i]
    instruction = str(data.get("instruction") or "").strip()[:600]
    if not instruction:
        raise HTTPException(400, "Write what to change (e.g. \"quita el perro de la derecha\").")
    src = data.get("file") or s.get("image")
    if not src or (src != s.get("image") and src not in s.get("options", [])):
        raise HTTPException(400, "This page has no picture to edit yet.")
    count = max(1, min(MAX_OPTIONS, int(data.get("count") or 1)))
    refs = [r for r in (data.get("refs") or []) if isinstance(r, dict)][:_max_refs(proj) - 1]
    if len(_edit_refs(proj, refs)) < len(refs):
        raise HTTPException(400, "One of the reference pictures is missing — remove it and add it again.")
    return _enqueue(pid, "edit", i=i, instruction=instruction, count=count, src=src, refs=refs)


@app.post("/api/projects/{pid}/edit-refs/upload")
async def upload_edit_ref(pid: str, file: UploadFile, label: str = Form(...)):
    """A picture to use while editing (a new character, a toy): saved with the story, nothing is marked for repaint."""
    _get(pid)
    label = label.strip()[:60]
    if not label:
        raise HTTPException(400, "Say what the picture shows (e.g. \"el perro Max\").")
    import secrets
    rel = f"refs/{C.key(label)}-{secrets.token_hex(3)}.png"
    _save_ref_picture(await file.read(), PR.path(pid) / rel)
    return {"file": rel, "label": label, "image": _ref_url(pid, PR.path(pid) / rel)}


@app.post("/api/projects/{pid}/options")
def paint_options(pid: str, data: dict):
    proj = _get(pid)
    n = len(proj["slides"])
    pages = sorted({int(i) for i in (data.get("pages") or []) if 0 <= int(i) < n})
    count = max(1, min(MAX_OPTIONS, int(data.get("count") or 5)))
    if not pages:
        raise HTTPException(400, "Choose at least one picture.")
    return _enqueue(pid, "options", pages=pages, count=count)


def _edit_now_and_during_job(pid: str, fn) -> dict:
    """Apply a small picture edit to the saved story; if a job is working on it, keep re-applying it on the job's saves."""
    if (JOBS.get(pid) or {}).get("state") in ("queued", "running"):
        PR.override(pid, fn)
    proj = _get(pid)
    fn(proj)
    return PR.save(proj)


# ---------------------------------------------------------------- a page's reference pictures
def _ref_url(pid: str, p: Path) -> str | None:
    if not p.exists():
        return None
    v = int(p.stat().st_mtime)
    if p.parent == C.CAST:
        return f"/cast/{p.name}?v={v}"
    if p.parent == C.CAST / "_heads":
        return f"/cast/_heads/{p.name}?v={v}"
    return f"/files/{pid}/{p.relative_to(PR.path(pid)).as_posix()}?v={v}"


def _ref_kind(pid: str, p: Path) -> str:
    if p.parent == C.CAST / "_heads":
        return "head"
    if p.parent == C.CAST:
        return "sheet"
    return "creature" if p.parent.name == "creatures" else "upload"


@app.get("/api/projects/{pid}/slides/{i}/refs")
def slide_refs(pid: str, i: int):
    """What the next painting of page i would send as reference pictures (and the page's edits)."""
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    s = proj["slides"][i]
    chars = _page_chars(proj, s)
    mx = _max_refs(proj)
    groups, _ = _plan_refs(proj, s, chars, mx, paint=False)
    edit = s.get("ref_edit") or {}
    uploaded = {f["file"]: f["label"] for f in edit.get("files", [])}
    items = []
    for names, ps in groups:
        kind = "lineup" if len(ps) > 1 else _ref_kind(pid, ps[0])
        it = {"labels": names, "kind": kind, "images": [_ref_url(pid, p) for p in ps]}
        if kind in ("creature", "upload"):
            it["file"] = ps[0].relative_to(PR.path(pid)).as_posix()
        items.append(it)
    used = {C.key(n) for names, _ in groups for n in names}
    people = {C.key(c["name"]): c["name"] for c in C.load_people()}
    people.update({C.key(c["name"]): c["name"] for c in chars})
    addable = [{"name": n, "image": _ref_url(pid, C.sheet(n))} for k, n in sorted(people.items(), key=lambda x: x[1])
               if k not in used and C.sheet(n)]
    return {"usable": _refs_usable(proj), "max": mx, "painter": "openai" if proj.get("painter") == "openai" else "local",
            "items": items, "off": edit.get("off", []), "add": edit.get("add", []),
            "files": [{"file": f, "label": l} for f, l in uploaded.items()], "addable": addable,
            "animals": _page_animals(s, chars),
            "outfits": [{"name": c["name"], "options": [o["name"] for o in c["outfits"]],
                         "pick": (s.get("outfits") or {}).get(c["name"], ""), "wearing": c.get("outfit"),
                         "story": (proj.get("outfits") or {}).get(c["name"], "")}
                        for c in chars if c.get("outfits") and C.mentions(s["prompt"], c["name"])],
            "last": s.get("refs") or [],
            # the prompt the next painting of this page sends, built exactly as _do_image builds it
            "next_prompt": PF.build(C.strip_outfit_tags(s["prompt"], chars), chars, proj.get("lang", "es"),
                                    (groups or None) if _refs_usable(proj) else None, s.get("animals"))}


@app.post("/api/projects/{pid}/slides/{i}/look/reset")
def reset_look(pid: str, i: int, data: dict):
    """{"name": "Aitana"}: page i goes back to the Characters page description (its Personajes entry is rewritten)."""
    name = str(data.get("name") or "")

    def change(p):
        if not 0 <= i < len(p["slides"]):
            raise HTTPException(404)
        s = p["slides"][i]
        looks = s.get("looks") or {}
        if name not in looks:
            return
        looks.pop(name)
        if not looks:
            s.pop("looks", None)
        usual = next((c["description"] for c in _page_chars(p, s) if c["name"] == name), None)
        if usual:
            s["prompt"] = PF.set_char_entry(s["prompt"], _entry_names(p, s), name, usual)
        if s.get("image"):
            s["image_stale"] = True
            p["video_stale"] = True
    _edit_now_and_during_job(pid, change)
    return get_project(pid)


@app.post("/api/projects/{pid}/slides/{i}/outfit")
def set_outfit(pid: str, i: int, data: dict):
    """{"name": "Aitana", "outfit": "pijama" | "-" (usual clothes) | "" (automatic)} for page i."""
    name, outfit = str(data.get("name") or ""), str(data.get("outfit") or "")

    def change(p):
        if not 0 <= i < len(p["slides"]):
            raise HTTPException(404)
        before = _outfits_now(p)
        o = p["slides"][i].setdefault("outfits", {})
        if outfit:
            o[name] = outfit
        else:
            o.pop(name, None)
        _mark_outfit_changes(p, before)
    return _edit_now_and_during_job(pid, change)


def _page_animals(s: dict, chars: list[dict]) -> list[dict]:
    scene = PF.scene_text(s["prompt"])
    present = [c for c in chars if C.mentions(s["prompt"], c["name"])]
    return [{"label": l, "real": PF.creature_is_real(l, scene, s.get("animals"))}
            for l in PF._creatures(scene, present, all_found=True)]


@app.post("/api/projects/{pid}/slides/{i}/animals")
def set_page_animal(pid: str, i: int, data: dict):
    """{"label": "la tortuga", "real": false} — on this page the word isn't a real animal (a turtle-shaped island):
    no "es un animal de verdad" line and no animal reference. The picture is marked for repaint."""
    label, real = str(data.get("label", "")), bool(data.get("real"))
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)

    def apply(p):
        s = p["slides"][i]
        s.setdefault("animals", {})[label] = real
        if s.get("image"):
            s["image_stale"] = True
    return _edit_now_and_during_job(pid, apply)


def _set_ref_edit(pid: str, i: int, change) -> dict:
    def apply(p):
        s = p["slides"][i]
        e = s.get("ref_edit") or {"off": [], "add": [], "files": []}
        for k in ("off", "add", "files"):
            e.setdefault(k, [])
        change(e)
        if any(e.values()):
            s["ref_edit"] = e
        else:
            s.pop("ref_edit", None)
        if s.get("image"):
            s["image_stale"] = True
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    return _edit_now_and_during_job(pid, apply)


@app.post("/api/projects/{pid}/slides/{i}/refs")
def edit_slide_refs(pid: str, i: int, data: dict):
    """{"op": "off"|"on"|"add"|"unadd"|"drop", "label"/"name"/"file": …} — one change to the page's references."""
    op = data.get("op")
    val = str(data.get("label") or data.get("name") or data.get("file") or "").strip()
    if not val or op not in ("off", "on", "add", "unadd", "drop"):
        raise HTTPException(400, "Bad reference change.")

    def change(e):
        if op == "off" and val not in e["off"]:
            e["off"].append(val)
        elif op == "on":
            e["off"] = [x for x in e["off"] if C.P._norm(x) != C.P._norm(val)]
        elif op == "add":
            if not C.sheet(val):
                raise HTTPException(400, f"{val} has no character sheet yet.")
            e["off"] = [x for x in e["off"] if C.P._norm(x) != C.P._norm(val)]
            if C.key(val) not in {C.key(x) for x in e["add"]}:
                e["add"].append(val)
        elif op == "unadd":
            e["add"] = [x for x in e["add"] if C.key(x) != C.key(val)]
        elif op == "drop":
            e["files"] = [f for f in e["files"] if f["file"] != val]
    out = _set_ref_edit(pid, i, change)
    if op == "drop" and val.startswith("refs/") and ".." not in val:
        still = any(f["file"] == val for s in out["slides"] for f in (s.get("ref_edit") or {}).get("files", []))
        if not still:
            (PR.path(pid) / val).unlink(missing_ok=True)
    return out


def _save_ref_picture(data: bytes, out: Path) -> None:
    from PIL import Image
    import io
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:
        raise HTTPException(400, "That file isn't a picture I can read (use PNG, JPG or WEBP).")
    im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    im.thumbnail((1536, 1536), Image.LANCZOS)
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out)


@app.post("/api/projects/{pid}/slides/{i}/refs/upload")
async def upload_slide_ref(pid: str, i: int, file: UploadFile, label: str = Form(...)):
    """A picture of anything (a castle, a boat, a creature) used as a reference for this page only."""
    label = label.strip()[:60]
    if not label:
        raise HTTPException(400, "Say what the picture shows (e.g. \"el castillo\").")
    import secrets
    rel = f"refs/{C.key(label)}-{secrets.token_hex(3)}.png"
    _save_ref_picture(await file.read(), PR.path(pid) / rel)
    return _set_ref_edit(pid, i, lambda e: e["files"].append({"file": rel, "label": label}))


@app.post("/api/projects/{pid}/creatures/replace")
async def replace_creature(pid: str, file: UploadFile, path: str = Form(...)):
    """Swap a story animal's painted reference (for every page of this story that uses it); those pages need a repaint."""
    if not re.fullmatch(r"creatures/[a-z0-9-]+\.png", path):
        raise HTTPException(400, "Bad reference.")
    _save_ref_picture(await file.read(), PR.path(pid) / path)
    proj = _get(pid)
    chars = PR.characters(proj)
    target = PR.path(pid) / path

    def mark(p):
        for s in p["slides"]:
            if s.get("image") and any(target in ps for _, ps in _plan_refs(p, s, _page_chars(p, s), _max_refs(p), paint=False)[0]):
                s["image_stale"] = True
    return _edit_now_and_during_job(pid, mark)


@app.post("/api/projects/{pid}/creatures/repaint")
def repaint_creature(pid: str, data: dict):
    """Forget a story animal's reference: the next painting of a page with it paints a new one."""
    path = str(data.get("path", ""))
    if not re.fullmatch(r"creatures/[a-z0-9-]+\.png", path):
        raise HTTPException(400, "Bad reference.")
    proj = _get(pid)
    chars = PR.characters(proj)
    target = PR.path(pid) / path
    hits = [n for n, s in enumerate(proj["slides"])
            if any(target in ps for _, ps in _plan_refs(proj, s, _page_chars(proj, s), _max_refs(proj), paint=False)[0])]
    target.unlink(missing_ok=True)

    def mark(p):
        for n in hits:
            if p["slides"][n].get("image"):
                p["slides"][n]["image_stale"] = True
    return _edit_now_and_during_job(pid, mark)


@app.post("/api/projects/{pid}/slides/{i}/choose")
def choose_option(pid: str, i: int, data: dict):
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    f = data.get("file")
    if f not in proj["slides"][i].get("options", []):
        raise HTTPException(400, "That picture isn't one of this page's options.")

    def use(p):
        s = p["slides"][i]
        if f in s.get("options", []) and s.get("image") != f:
            s["image"], s["image_stale"] = f, False
            p["video_stale"] = True
    return _edit_now_and_during_job(pid, use)


@app.post("/api/projects/{pid}/slides/{i}/versions/delete")
def delete_version(pid: str, i: int, data: dict):
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    f = data.get("file")
    if f not in proj["slides"][i].get("options", []):
        raise HTTPException(400, "That picture isn't in this page's history.")

    def drop(p):
        s = p["slides"][i]
        hist = s.get("options", [])
        if f not in hist:
            return
        k = hist.index(f)
        hist.remove(f)
        if s.get("image") == f:                # deleted the one in use: fall back to its neighbour
            s["image"] = hist[min(k, len(hist) - 1)] if hist else None
            if not s["image"]:
                s["image_stale"] = True
            p["video_stale"] = True
        if len(hist) <= 1:
            s.pop("options", None)
    out = _edit_now_and_during_job(pid, drop)
    (PR.path(pid) / f).unlink(missing_ok=True)
    return out


@app.post("/api/projects/{pid}/slides/{i}/options/clear")
def clear_options(pid: str, i: int):
    """Keep the chosen picture, delete the other options."""
    proj = _get(pid)
    if not 0 <= i < len(proj["slides"]):
        raise HTTPException(404)
    keep = proj["slides"][i].get("image")
    gone = [f for f in proj["slides"][i].get("options", []) if f != keep]

    def clear(p):
        s = p["slides"][i]
        s["options"] = [f for f in s.get("options", []) if f not in gone]
        if len(s["options"]) <= 1:
            s.pop("options", None)
    out = _edit_now_and_during_job(pid, clear)
    for f in gone:
        (PR.path(pid) / f).unlink(missing_ok=True)
    return out


@app.post("/api/projects/{pid}/slides/{i}/audio")
def regen_audio(pid: str, i: int):
    if not 0 <= i < len(_get(pid)["slides"]):
        raise HTTPException(404)
    return _enqueue(pid, "audio", i=i)


@app.post("/api/projects/{pid}/video")
def rebuild_video(pid: str):
    return _enqueue(pid, "video")


@app.post("/api/projects/{pid}/music")
async def upload_music(pid: str, file: UploadFile):
    proj = _get(pid)
    ext = Path(file.filename or "music.mp3").suffix.lower()
    if ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"):
        raise HTTPException(400, "Use an mp3, wav, m4a, aac, ogg or flac file.")
    rel = f"music{ext}"
    (PR.path(pid) / rel).write_bytes(await file.read())
    proj["music"], proj["video_stale"] = rel, True
    proj["music_mode"] = "file"
    PR.save(proj)
    return get_project(pid)


@app.delete("/api/projects/{pid}/music")
def remove_music(pid: str):
    proj = _get(pid)
    if proj.get("music"):
        (PR.path(pid) / proj["music"]).unlink(missing_ok=True)
    proj["music"], proj["video_stale"] = None, True
    PR.save(proj)
    return get_project(pid)


# ---------------------------------------------------------------- music library
@app.get("/api/music")
def list_music():
    return {"tracks": M.library(), "moods": {k: [v[0], v[1]] for k, v in M.MOODS.items()},
            "generator": MUSIC_PY.exists(), "job": JOBS.get("__music__")}


@app.post("/api/music")
async def upload_track(file: UploadFile, name: str = "", tags: str = ""):
    import tempfile
    with tempfile.TemporaryDirectory(prefix="sb_music_") as td:
        src = Path(td) / ("in" + Path(file.filename or "track.mp3").suffix.lower())
        src.write_bytes(await file.read())
        try:
            item = M.add(name or Path(file.filename or "pista").stem, src, tags)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:
            raise HTTPException(400, "I couldn't read that file — use an MP3, M4A, WAV or similar.")
    return {**list_music(), "added": item}


@app.put("/api/music/{tid}")
def edit_track(tid: str, data: dict):
    try:
        M.update(tid, data.get("name"), data.get("tags"))
    except KeyError:
        raise HTTPException(404, "Track not found")
    return list_music()


@app.delete("/api/music/{tid}")
def delete_track(tid: str):
    M.delete(tid)
    return list_music()


MUSIC_PY = Path(__file__).parent / ".venv-music" / "bin" / "python"
MOOD_PROMPTS = {
    "aventura": "playful orchestral adventure, bouncy strings, French horn melody, light percussion",
    "accion": "energetic chase music, fast pizzicato strings, snare drum, brass hits, exciting but friendly",
    "misterio": "curious mysterious music, soft celesta, plucked harp, low strings, tiptoe rhythm",
    "tension": "light suspense, low strings ostinato, ticking percussion, building tension, not scary",
    "alegre": "happy cheerful music, ukulele, glockenspiel, whistling melody, hand claps",
    "magica": "magical sparkling music, celesta, harp glissandos, soft choir pads, wonder",
    "tierna": "tender warm music, gentle piano and soft strings, heartfelt",
    "triunfo": "triumphant celebration, full orchestra, brass fanfare, joyful",
    "dormir": "soft lullaby, music box, gentle piano, slow and calm, sleepy",
    "calma": "calm peaceful music, acoustic guitar and flute, sunny afternoon",
}


def _mood_prompt(tags: list[str], extra: str = "") -> str:
    mood_bits = "; ".join(MOOD_PROMPTS[t] for t in tags if t in MOOD_PROMPTS)
    return ", ".join(x for x in ["Instrumental background music for a children's animated storybook film, "
                                 "orchestral storybook style, loopable, no big ending",
                                 mood_bits, (extra or "").strip()] if x)[:500]


def compose(jobs: list[dict], status=None) -> list[dict]:
    """Compose tracks with ACE-Step (one model load for all) and add them to the library.
    jobs: [{"name", "tags", "prompt"?, "duration"}] → library items (None for a failed one)."""
    import subprocess
    import tempfile
    images.unload()          # the music model needs the memory
    voice.unload()
    out_items: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="sb_gen_") as td:
        batch = []
        for k, j in enumerate(jobs):
            tags = M.clean_tags(j.get("tags") or [])
            batch.append({"prompt": _mood_prompt(tags, j.get("prompt", "")), "seed": -1,
                          "duration": max(30, min(240, float(j.get("duration") or 120))),
                          "out": str(Path(td) / f"gen{k}.wav"), "name": j.get("name"), "tags": tags})
        (Path(td) / "batch.json").write_text(json.dumps(batch))
        proc = subprocess.Popen([str(MUSIC_PY), str(Path(__file__).parent / "storybook" / "music_worker.py"),
                                 "--batch", str(Path(td) / "batch.json")],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        k = 0
        if status:
            status(0, len(batch))
        for line in proc.stdout:
            if not line.startswith("@@"):
                continue
            res, job = json.loads(line[2:]), batch[k]
            k += 1
            item = None
            if res.get("ok") and Path(job["out"]).exists():
                item = M.add(job["name"] or " + ".join(job["tags"]) or "Pista compuesta", Path(job["out"]),
                             job["tags"], source="generated", prompt=job["prompt"])
            out_items.append(item)
            if status:
                status(k, len(batch))
        proc.wait()
    return out_items


def _run_music_job(args: dict) -> None:
    name = args.get("name") or "track"
    _status("__music__", state="running", message=f"Composing “{name}” (loading model…)")
    items = compose([args])
    if not items or not items[0]:
        raise RuntimeError("Music generation failed.")
    _status("__music__", state="done", message=f"Added “{items[0]['name']}” to the library", track=items[0]["id"])


def missing_moods(proj: dict) -> list[str]:
    """Moods of this story's music sections that no library track is tagged with (pinned sections excepted)."""
    if music_mode(proj) != "auto":
        return []
    have = {t for tr in M.library() for t in tr.get("tags", [])}
    pins = proj.get("music_pins") or {}
    out = []
    for sec in M.sections(proj["slides"]):
        if str(sec["start"]) not in pins and sec["mood"] not in have and sec["mood"] in M.MOODS and sec["mood"] not in out:
            out.append(sec["mood"])
    return out


def _compose_missing(proj: dict) -> None:
    pid = proj["id"]
    if not proj.get("compose_missing", True) or not MUSIC_PY.exists():
        return
    moods = missing_moods(proj)
    if not moods:
        return
    labels = ", ".join(f"{M.MOODS[m][0]} {M.MOODS[m][1]}" for m in moods)
    jobs = [{"name": f"{M.MOODS[m][1].capitalize()} (compuesta)", "tags": [m], "duration": 150} for m in moods]
    compose(jobs, status=lambda a, b: _status(pid, state="running", stage="music", done=a, total=b,
                                              message=f"Composing music the library doesn't have: {labels} "
                                                      f"({a}/{b}, ~2–4 min each)"))


@app.post("/api/music/generate")
def generate_track(data: dict):
    if not MUSIC_PY.exists():
        raise HTTPException(400, "The music generator (ACE-Step) isn't installed.")
    if not M.clean_tags(data.get("tags") or []) and not (data.get("prompt") or "").strip():
        raise HTTPException(400, "Pick at least one mood (or describe the music).")
    _status("__music__", state="queued", message="Waiting in line…", track=None)
    Q.put(("__music__", "music", data))
    return {"ok": True}


# ---------------------------------------------------------------- global characters + sheets
@app.get("/api/cast")
def list_cast():
    people = C.load_people()
    for c in people:
        c["height_est"] = C.height_cm({"description": c["description"]})
    return {"people": people, "sheets": C.list_all(), "klein": images.klein_available()}


@app.put("/api/cast/people")
def save_people(data: dict):
    old = C.load_people()
    for c in data.get("people") or []:
        for o in c.get("outfits") or []:
            C.rename_outfit_sheet(str(c.get("name") or "").strip(), str(o.get("was") or "").strip(), str(o.get("name") or "").strip())
    C.save_people(data.get("people") or [])
    out = list_cast()
    out["repaint"] = PR.refresh_prompts(old)
    was = {(C.key(c["name"]), C.key(o["name"])): o["clothes"] for c in old for o in c.get("outfits") or []}
    for c in C.load_people():
        for o in c.get("outfits") or []:
            if was.get((C.key(c["name"]), C.key(o["name"]))) != o["clothes"]:
                _mark_outfit_stale(c["name"], o["name"])
    return out


def _mark_cast_stale(name: str) -> None:
    """A sheet changed: every story's pictures of that character need repainting."""
    for f in PR.PROJECTS.glob("*/project.json"):
        proj = PR.load(f.parent.name)
        hit = False
        for s in proj["slides"]:
            if s.get("image") and C.mentions(s["prompt"], name):
                s["image_stale"] = hit = True
        if hit:
            proj["video_stale"] = True
            PR.save(proj)


@app.post("/api/cast/{name}")
async def upload_sheet(name: str, file: UploadFile):
    try:
        C.save(name, await file.read())
    except Exception:
        raise HTTPException(400, "That file isn't a picture I can read (use PNG, JPG or WEBP).")
    _sheet_changed(name)
    return list_cast()


@app.delete("/api/cast/{name}")
def delete_sheet(name: str):
    C.delete(name)
    _sheet_changed(name)
    return list_cast()


def _sheet_changed(name: str) -> None:
    if "::" in name:
        _mark_outfit_stale(*name.split("::", 1))
    else:
        _mark_cast_stale(name)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _get(pid)
    shutil.rmtree(PR.path(pid))
    return {"ok": True}


@app.get("/api/projects/{pid}/download")
def download(pid: str):
    proj = _get(pid)
    f = PR.path(pid) / "final.mp4"
    if not f.exists():
        raise HTTPException(404, "No video yet")
    return FileResponse(f, media_type="video/mp4", filename=f"{PR.slugify(proj['title'])}.mp4")


app.mount("/files", StaticFiles(directory=PR.PROJECTS), name="files")
C.CAST.mkdir(exist_ok=True)
app.mount("/cast", StaticFiles(directory=C.CAST), name="cast")
M.MUSIC.mkdir(exist_ok=True)
app.mount("/music", StaticFiles(directory=M.MUSIC), name="music")
app.mount("/fonts", StaticFiles(directory=Path(__file__).parent / "fonts"), name="fonts")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


if __name__ == "__main__":
    import uvicorn
    import os
    import socket
    import subprocess
    host = os.environ.get("STORYBOOK_HOST", "0.0.0.0")      # 0.0.0.0 = reachable from the local network
    if host == "0.0.0.0":
        names = []
        try:
            names.append(subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip() + ".local")
        except Exception:
            pass
        try:
            s_ = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s_.connect(("192.168.0.1", 9))          # no packet is sent; just picks the LAN interface
            names.append(s_.getsockname()[0])
            s_.close()
        except Exception:
            pass
        for n in filter(None, names):
            print(f"Storybook on your network: http://{n}:4810", flush=True)
    uvicorn.run(app, host=host, port=4810)
