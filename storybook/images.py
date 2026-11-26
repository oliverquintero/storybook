"""Local illustrations on Apple Silicon via mflux (free, offline once downloaded).

- No character sheets → Z-Image Turbo (text only).
- Character sheets for anyone on the page → FLUX.2 klein 9B (4B if 9B isn't installed), which paints from the prompt *and* the
  reference pictures, so the characters keep the same face, hair and clothes on every page.
Only one model is kept in memory at a time.
"""
from __future__ import annotations

import gc
import tempfile
import threading
from pathlib import Path

from PIL import Image

SIZES = {
    "landscape": (1344, 768),   # -> 1920x1080 video
    "portrait": (768, 1344),    # -> 1080x1920 reel
}

MODELS = Path(__file__).resolve().parent.parent / "models"
LOCAL_Q8 = MODELS / "z-image-turbo-q8"
KLEIN_Q8 = MODELS / "flux2-klein-4b-q8"
KLEIN9_Q8 = MODELS / "flux2-klein-9b-q8"    # better anatomy (fewer extra arms/legs); ~1 min/picture; non-commercial
MAX_REFS = 4          # more references = slower and muddier
REF_SIDE = 768        # references are shrunk to this longest side (speed; detail is plenty)

_model = None
_kind: str | None = None
_lock = threading.Lock()


def klein_available() -> bool:
    return KLEIN9_Q8.exists() or KLEIN_Q8.exists()


def _free() -> None:
    global _model, _kind
    _model, _kind = None, None
    gc.collect()
    try:
        import mlx.core as mx
        mx.clear_cache()
    except Exception:
        pass


def _load(kind: str):
    global _model, _kind
    if _model is not None and _kind == kind:
        return _model
    _free()
    from mflux.models.common.config import ModelConfig
    if kind == "klein":
        from mflux.models.flux2.variants.edit.flux2_klein_edit import Flux2KleinEdit
        if KLEIN9_Q8.exists():
            _model = Flux2KleinEdit(model_config=ModelConfig.flux2_klein_9b(), model_path=str(KLEIN9_Q8))
        elif KLEIN_Q8.exists():
            _model = Flux2KleinEdit(model_config=ModelConfig.flux2_klein_4b(), model_path=str(KLEIN_Q8))
        else:
            _model = Flux2KleinEdit(model_config=ModelConfig.flux2_klein_4b(), quantize=8)
    else:
        from mflux.models.z_image import ZImage
        if LOCAL_Q8.exists():
            # Pre-quantized copy (made once with `mflux-save`): loads fast, ~11 GB peak.
            _model = ZImage(model_config=ModelConfig.z_image_turbo(), model_path=str(LOCAL_Q8))
        else:
            # Quantizes on the fly from the full weights — works, but peaks ~25 GB.
            _model = ZImage(model_config=ModelConfig.z_image_turbo(), quantize=8)
    _kind = kind
    return _model


def unload():
    """Free the memory the image model holds once a batch is done."""
    with _lock:
        _free()


def _sheet(path: Path) -> Image.Image:
    """A character sheet on white, cropped to the character (more of the reference = the character)."""
    im = Image.open(path)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))   # transparent sheets → white background
        bg.paste(im, mask=im.getchannel("A"))
        im = bg
    im = im.convert("RGB")
    ink = Image.eval(im.convert("L"), lambda v: 255 if v < 242 else 0).getbbox()   # non-white area
    if ink:
        pad = int(0.04 * max(im.size))
        x0, y0, x1, y1 = ink
        im = im.crop((max(0, x0 - pad), max(0, y0 - pad), min(im.width, x1 + pad), min(im.height, y1 + pad)))
    return im


def _lineup(paths: list[Path], scales: list | None = None) -> Image.Image:
    """Several sheets side by side on white, feet on one line, each as tall as its character is (scales: height ÷ the
    tallest in the picture; None = full height) — for when there are more characters than slots."""
    h = 900
    figs = []
    for k, p in enumerate(paths):
        im = _sheet(p)
        fh = max(1, round(h * ((scales[k] if scales and scales[k] else 1.0))))
        figs.append(im.resize((max(1, round(im.width * fh / im.height)), fh), Image.LANCZOS))
    gap = 60
    out = Image.new("RGB", (sum(f.width for f in figs) + gap * (len(figs) + 1), h + 2 * gap), "white")
    x = gap
    for f in figs:
        out.paste(f, (x, gap + h - f.height))
        x += f.width + gap
    return out


def _to_scale(im: Image.Image, scale: float | None) -> Image.Image:
    """A smaller character stands smaller in its reference: white space above it, feet at the bottom. The picture model
    copies sizes from the references far more than it follows "3 years old" or "his head reaches her shoulder"."""
    if not scale or scale >= 0.97:
        return im
    H = round(im.height / scale)
    out = Image.new("RGB", (im.width, H), "white")
    out.paste(im, (0, H - im.height))
    return out


def ref_image(r, scale=None) -> Image.Image:
    """One reference picture: a sheet (scaled to its character's height) or a lineup of several."""
    if isinstance(r, (list, tuple)):
        return _lineup(r, scale if isinstance(scale, (list, tuple)) else None)
    return _to_scale(_sheet(r), scale)


def _small_refs(refs: list, tmp: Path, scales: list | None = None) -> list[str]:
    out = []
    for k, r in enumerate(refs[:MAX_REFS]):
        im = ref_image(r, scales[k] if scales and k < len(scales) else None)
        im.thumbnail((REF_SIDE, REF_SIDE), Image.LANCZOS)
        p = tmp / f"ref{k}.png"
        im.save(p)
        out.append(str(p))
    return out


EDIT_KEEP = "Keep everything else exactly the same: the same characters with the same faces, hair, clothes and poses, the same background, framing, lighting, colors and style."


def edit_prompt(instruction: str, refs: list | None = None) -> str:
    """The edit instruction; with extra references (label, path), say which image is which."""
    text = instruction.strip().rstrip('.') + "."
    if refs:
        parts = [f"image {k + 2} shows {label}" for k, (label, _) in enumerate(refs)]
        text = (f"Image 1 is the picture to change; " + ", ".join(parts) +
                " — draw them exactly as they look there (same face, hair, clothes and colors), in the style of image 1. " + text)
    return f"{text} {EDIT_KEEP}"


def edit(src: Path, instruction: str, out_path: Path, *, seed: int, orientation: str = "landscape",
         refs: list | None = None) -> None:
    """Change one thing in a finished picture ("quita el perro de la derecha") with FLUX.2 klein's edit mode:
    the picture is the first reference, then any extra references [(label, path)] (a character to add);
    everything else is asked to stay as it is."""
    refs = (refs or [])[:MAX_REFS - 1]
    width, height = SIZES.get(orientation, SIZES["landscape"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        model = _load("klein")
        with tempfile.TemporaryDirectory(prefix="sb_edit_") as td:
            im = Image.open(src).convert("RGB").resize((width, height), Image.LANCZOS)
            p = Path(td) / "src.png"
            im.save(p)
            extra = _small_refs([path for _, path in refs], Path(td))
            image = model.generate_image(seed=seed, prompt=edit_prompt(instruction, refs),
                                         width=width, height=height, num_inference_steps=4, guidance=1.0,
                                         image_paths=[str(p), *extra])
        image.save(path=str(out_path), overwrite=True)


def generate(prompt: str, out_path: Path, *, seed: int, orientation: str = "landscape",
             refs: list | None = None, scales: list | None = None) -> str:
    """Paint one picture. Returns which model painted it ("klein" or "zimage").
    Each ref is a sheet path, or a list of sheet paths combined into one lineup picture."""
    width, height = SIZES.get(orientation, SIZES["landscape"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if refs:
            model = _load("klein")
            with tempfile.TemporaryDirectory(prefix="sb_refs_") as td:
                image = model.generate_image(seed=seed, prompt=prompt, width=width, height=height,
                                             num_inference_steps=4, guidance=1.0,
                                             image_paths=_small_refs(refs, Path(td), scales))
            kind = "klein"
        else:
            model = _load("zimage")
            image = model.generate_image(seed=seed, prompt=prompt, width=width, height=height,
                                         num_inference_steps=9, guidance=0.0)
            kind = "zimage"
        image.save(path=str(out_path), overwrite=True)
    return kind
