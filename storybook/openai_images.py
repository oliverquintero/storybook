"""Pictures painted by OpenAI's image API (paid, needs the user's own API key).

Same prompt and the same character sheets as the local painter, but every sheet goes in as its own reference
(up to MAX_REFS), so scenes with 5+ characters don't need a lineup picture. The result is cropped to the video's
exact shape (16:9 or 9:16). The key lives in settings.json next to the app (git-ignored), never in a project.
"""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path

import httpx
from PIL import Image

from . import images

APP = Path(__file__).resolve().parent.parent
SETTINGS = APP / "settings.json"
API = "https://api.openai.com/v1"
MODEL = "gpt-image-2.6-sunburst"
QUALITIES = ["low", "medium", "high"]
MAX_REFS = 10
OUT = {"landscape": (16, 9), "portrait": (9, 16)}
# 2K first: the video's Ken Burns zooms in up to 1.12×, so a 1920-wide picture would be upscaled at the tightest
# point; 2560 wide stays sharp. The standard 3:2 size (cropped to 16:9) if the API refuses 2K.
SIZES = {"landscape": ["2560x1440", "1536x1024"], "portrait": ["1440x2560", "1024x1536"]}
# USD per million tokens (GPT Image 2.6) — only for the running cost shown in the app.
PRICE = {"text_in": 5.0, "image_in": 8.0, "out": 30.0}


def _settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(data: dict) -> None:
    SETTINGS.write_text(json.dumps(data, indent=1))
    os.chmod(SETTINGS, 0o600)


def key() -> str:
    return os.environ.get("OPENAI_API_KEY") or _settings().get("openai_key", "")


def available() -> bool:
    return bool(key())


def status() -> dict:
    k = key()
    return {"configured": bool(k), "hint": f"…{k[-4:]}" if k else "", "model": model(),
            "from_env": bool(os.environ.get("OPENAI_API_KEY"))}


def model() -> str:
    return _settings().get("openai_model") or MODEL


def set_key(k: str) -> dict:
    k = (k or "").strip()
    data = _settings()
    if not k:
        data.pop("openai_key", None)
        _save(data)
        return status()
    r = httpx.get(f"{API}/models", headers={"Authorization": f"Bearer {k}"}, timeout=20)
    if r.status_code == 401:
        raise ValueError("OpenAI says this API key is not valid.")
    r.raise_for_status()
    data["openai_key"] = k
    _save(data)
    return status()


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _ref_files(refs: list, scales: list | None = None) -> list[tuple[str, tuple[str, bytes, str]]]:
    files = []
    for k, r in enumerate(refs[:MAX_REFS]):
        im = images.ref_image(r, scales[k] if scales and k < len(scales) else None)
        im.thumbnail((1024, 1024), Image.LANCZOS)
        files.append(("image[]", (f"ref{k + 1}.png", _png(im), "image/png")))
    return files


def _fit(im: Image.Image, orientation: str) -> Image.Image:
    """Center-crop to the video's shape (16:9 or 9:16), keeping the full resolution for the Ken Burns zoom."""
    W, H = OUT.get(orientation, OUT["landscape"])
    target = W / H
    w, h = im.size
    if abs(w / h - target) < 0.01:
        return im
    if w / h > target:
        nw = round(h * target)
        return im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    nh = round(w / target)
    return im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))


def cost(usage: dict | None) -> float:
    if not usage:
        return 0.0
    d = usage.get("input_tokens_details") or {}
    text_in = d.get("text_tokens", usage.get("input_tokens", 0) if not d else 0)
    image_in = d.get("image_tokens", 0)
    out = usage.get("output_tokens", 0)
    return round((text_in * PRICE["text_in"] + image_in * PRICE["image_in"] + out * PRICE["out"]) / 1e6, 4)


def edit(src: Path, instruction: str, out_path: Path, *, orientation: str = "landscape", quality: str = "medium",
         refs: list | None = None) -> dict:
    """Change one thing in a finished picture; the picture goes in at up to 2048 px so details survive."""
    k = key()
    if not k:
        raise RuntimeError("Add your OpenAI API key first (⚙️ Settings).")
    from . import images
    im = Image.open(src).convert("RGB")
    im.thumbnail((2048, 2048), Image.LANCZOS)
    refs = (refs or [])[:MAX_REFS - 1]
    prompt = images.edit_prompt(instruction, refs)
    extra = _ref_files([path for _, path in refs])
    last = None
    for size in SIZES.get(orientation, SIZES["landscape"]):
        fields = {"model": model(), "prompt": prompt, "size": size,
                  "quality": quality if quality in QUALITIES else "medium", "n": "1"}
        r = httpx.post(f"{API}/images/edits", headers={"Authorization": f"Bearer {k}"}, data=fields,
                       files=[("image[]", ("picture.png", _png(im), "image/png")), *extra], timeout=300)
        if r.status_code == 400 and "size" in r.text.lower():
            last = r
            continue
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:300]
            raise RuntimeError(f"OpenAI: {msg}")
        body = r.json()
        out = Image.open(io.BytesIO(base64.b64decode(body["data"][0]["b64_json"]))).convert("RGB")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _fit(out, orientation).save(out_path)
        return {"usd": cost(body.get("usage")), "size": size}
    raise RuntimeError(f"OpenAI refused every size: {last.text[:300] if last is not None else ''}")


def generate(prompt: str, out_path: Path, *, orientation: str = "landscape", refs: list | None = None,
             quality: str = "medium", scales: list | None = None) -> dict:
    """Paint one picture. Returns {"usd": cost of this call, "size": the size OpenAI painted}."""
    k = key()
    if not k:
        raise RuntimeError("Add your OpenAI API key first (⚙️ Settings).")
    quality = quality if quality in QUALITIES else "medium"
    headers = {"Authorization": f"Bearer {k}"}
    last = None
    for size in SIZES.get(orientation, SIZES["landscape"]):
        fields = {"model": model(), "prompt": prompt, "size": size, "quality": quality, "n": "1"}
        if refs:
            r = httpx.post(f"{API}/images/edits", headers=headers, data=fields, files=_ref_files(refs, scales), timeout=300)
        else:
            r = httpx.post(f"{API}/images/generations", headers=headers, json={**fields, "n": 1}, timeout=300)
        if r.status_code == 400 and "size" in r.text.lower():
            last = r          # this model only takes its standard sizes: try the next one
            continue
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:300]
            raise RuntimeError(f"OpenAI: {msg}")
        body = r.json()
        im = Image.open(io.BytesIO(base64.b64decode(body["data"][0]["b64_json"]))).convert("RGB")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _fit(im, orientation).save(out_path)
        return {"usd": cost(body.get("usage")), "size": size}
    raise RuntimeError(f"OpenAI refused every size: {last.text[:300] if last is not None else ''}")
