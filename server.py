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

from fastapi import FastAPI, HTTPException, UploadFile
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


def _do_image(proj: dict, i: int, new_seed: bool = False, as_option: bool = False) -> None:
    """Paint page i. as_option: add the picture to the page's options instead of replacing its picture
    (the current picture stays until the user picks another one)."""
    s = proj["slides"][i]
    if new_seed or as_option:
        s["seed"] = random.randint(1000, 999999)
    rel = _versioned(f"img/s{i:02d}{'_opt' if as_option else ''}.png")
    prompt, refs = s["prompt"], []
    names: list[str] = []
    chars = PR.characters(proj)
    groups = None
    use_openai = proj.get("painter") == "openai"
    max_refs = OI.MAX_REFS if use_openai else images.MAX_REFS
    if proj.get("use_sheets", True) and (use_openai or images.klein_available()):
        found = C.refs_for(s["prompt"], chars)
        if found:
            groups = C.plan_refs(found, max_refs, C.animals(chars))
            refs = [ps[0] if len(ps) == 1 else ps for _, ps in groups]
            names = [C.key(n) for n, _ in found]
            # Story animals without a sheet (a raccoon, a flying fox) get a painted reference of their own:
            # without one, the model dresses them in a kid's clothes or gives a kid their tail.
            present = [c for c in chars if C.mentions(s["prompt"], c["name"])]
            scene = PF.scene_text(s["prompt"])
            for label in PF._creatures(scene, present):
                if len(groups) >= max_refs:
                    break
                groups.append(([label], [_creature_ref(proj, label, scene)]))
                names.append(label)
            # Image order = order of appearance in the scene: when the scene opens with "Una criatura…" and image 1
            # is Sarita, the model hands Sarita's clothes to the creature.
            groups = _scene_order(groups, scene)
            refs = [ps[0] if len(ps) == 1 else ps for _, ps in groups]
    # scene first, short descriptions, under the models' 512-token limit
    prompt = PF.build(s["prompt"], chars, proj.get("lang", "es"), groups)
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


def _creature_ref_locked(proj: dict, label: str, scene: str) -> Path:
    word = label.split()[-1]
    winged = bool(re.search(PF.WINGED_RE, C.P._norm(scene))) and C.P._norm(word) not in PF.WINGED_KINDS
    w = C.P._norm(word)
    t = C.P._norm(scene)
    baby = bool(re.search(r"\b(bebe|cria|baby)s?\s+(de\s+)?" + w, t) or re.search(r"\b" + w + r"\s+bebe", t))
    path = PR.path(proj["id"]) / "creatures" / f"{C.key(word)}{'-bebe' if baby else ''}{'-alado' if winged else ''}.png"
    if not path.exists():
        es = proj.get("lang", "es") == "es"
        scaly = C.P._norm(word) in PF.SCALY_KINDS
        what = ((f"Un bebé {word} recién nacido, pequeño y tierno, de cabeza grande" if baby else
                 f"{label[0].upper()}{label[1:]} de verdad") + (', con alas de plumas en la espalda' if winged else '') if es
                else (f"A newborn baby {word}, small and cute, with a big head" if baby else f"A real {word}")
                + (' with feathered wings on its back' if winged else ''))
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
    for i, upd in enumerate(data.get("slides") or []):
        if i >= len(proj["slides"]):
            break
        s = proj["slides"][i]
        if "text" in upd and upd["text"] != s["text"]:
            s["text"], s["audio_stale"] = upd["text"], True
        if "prompt" in upd and upd["prompt"] != s["prompt"]:
            s["prompt"], s["image_stale"] = upd["prompt"], True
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
    C.save_people(data.get("people") or [])
    out = list_cast()
    out["repaint"] = PR.refresh_prompts(old)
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
    _mark_cast_stale(name)
    return list_cast()


@app.delete("/api/cast/{name}")
def delete_sheet(name: str):
    C.delete(name)
    _mark_cast_stale(name)
    return list_cast()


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
