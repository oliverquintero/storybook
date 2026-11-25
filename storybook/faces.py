"""Where the faces are in a picture — so captions never cover them. Uses Apple's Vision framework (built into
macOS, offline, fast): human faces (works on 3D-cartoon kids), whole people as a fallback, and dogs/cats.
Boxes are normalized (x0, y0, x1, y1) with y going down. Results are cached next to the picture."""
from __future__ import annotations

import json
from pathlib import Path


def _run(path: Path) -> dict:
    import Quartz
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(str(path))
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    faces = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    people = Vision.VNDetectHumanRectanglesRequest.alloc().init()
    try:
        people.setUpperBodyOnly_(False)
    except Exception:
        pass
    animals = Vision.VNRecognizeAnimalsRequest.alloc().init()
    ok, _ = handler.performRequests_error_([faces, people, animals], None)

    def boxes(req, min_conf=0.3):
        out = []
        for r in (req.results() or []):
            if r.confidence() < min_conf:
                continue
            b = r.boundingBox()          # origin bottom-left, normalized
            x, y, w, h = b.origin.x, b.origin.y, b.size.width, b.size.height
            out.append([round(x, 4), round(1 - y - h, 4), round(x + w, 4), round(1 - y, 4)])
        return out

    return {"faces": boxes(faces), "people": boxes(people), "animals": boxes(animals)}


def detect(path: Path) -> dict:
    path = Path(path)
    cache = path.with_suffix(".faces.json")
    if cache.exists() and cache.stat().st_mtime >= path.stat().st_mtime:
        try:
            return json.loads(cache.read_text())
        except Exception:
            pass
    try:
        res = _run(path)
    except Exception:
        res = {"faces": [], "people": [], "animals": []}
    try:
        cache.write_text(json.dumps(res))
    except Exception:
        pass
    return res


def keep_out(path: Path) -> list[tuple[float, float, float, float]]:
    """Areas captions must avoid: each face grown a little (hair, bows, ears); for people/animals whose face wasn't
    found, the top part of their body box (where the head is)."""
    d = detect(path)
    out = []
    for x0, y0, x1, y1 in d["faces"]:
        w, h = x1 - x0, y1 - y0
        out.append((x0 - 0.35 * w, y0 - 0.55 * h, x1 + 0.35 * w, y1 + 0.25 * h))

    def has_face(b):
        return any(f[0] < b[2] and f[2] > b[0] and f[1] < b[3] and f[3] > b[1] for f in d["faces"])
    for x0, y0, x1, y1 in d["people"] + d["animals"]:
        if not has_face((x0, y0, x1, y1)):
            h = y1 - y0
            out.append((x0, y0 - 0.05 * h, x1, y0 + 0.40 * h))   # head region
    return out
