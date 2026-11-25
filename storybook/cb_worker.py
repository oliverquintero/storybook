"""Chatterbox Multilingual worker — runs in its own venv (.venv-voice), driven by storybook/voice.py.

Reads one JSON request per line on stdin: {"text", "ref", "lang", "exag", "cfg", "seed", "out"}
and answers one line "@@{json}" on stdout once the WAV is written. Anything else on stdout is log noise.
"""
import json
import sys
import warnings

warnings.filterwarnings("ignore")

import soundfile as sf
import torch

_load = torch.load   # the published weights were saved on CUDA — load them on this Mac
torch.load = lambda *a, **k: _load(*a, **{**k, "map_location": k.get("map_location") or "cpu"})

from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # noqa: E402

dev = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
model = ChatterboxMultilingualTTS.from_pretrained(device=dev)
print("@@" + json.dumps({"ready": True}), flush=True)

for line in sys.stdin:
    try:
        r = json.loads(line)
        torch.manual_seed(int(r.get("seed", 7)))
        wav = model.generate(r["text"], language_id=r.get("lang", "es"), audio_prompt_path=r["ref"],
                             exaggeration=float(r.get("exag", 0.5)), cfg_weight=float(r.get("cfg", 0.5)))
        a = wav.squeeze(0).cpu().numpy()
        sf.write(r["out"], a, model.sr)
        print("@@" + json.dumps({"ok": True, "dur": len(a) / model.sr}), flush=True)
    except Exception as e:  # keep the worker alive; the caller decides what to do
        print("@@" + json.dumps({"ok": False, "error": str(e)[:400]}), flush=True)
