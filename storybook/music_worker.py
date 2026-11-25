"""Generate one instrumental track with ACE-Step 1.5 (runs in its own venv: .venv-music, MLX on Apple Silicon).

Usage: .venv-music/bin/python storybook/music_worker.py --prompt "…" --duration 90 --out track.wav [--seed 7]
   or: … --batch jobs.json   ([{"prompt", "duration", "out"}, …] — the model loads once for all of them)
Prints one "@@{json}" line per track. First run downloads the model into vendor/ACE-Step-1.5/checkpoints.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "vendor" / "ACE-Step-1.5"
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ACESTEP_LM_BACKEND", "mlx")
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt")
    ap.add_argument("--duration", type=float, default=90)
    ap.add_argument("--out")
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--batch")
    a = ap.parse_args()
    jobs = json.loads(Path(a.batch).read_text()) if a.batch else [
        {"prompt": a.prompt, "duration": a.duration, "out": a.out, "seed": a.seed}]

    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music
    from acestep.llm_inference import LLMHandler

    t = time.time()
    dit = AceStepHandler()
    msg, ok = dit.initialize_service(project_root=str(ROOT), config_path="acestep-v15-turbo", device="auto")
    if not ok:
        for _ in jobs:
            print("@@" + json.dumps({"ok": False, "error": f"init: {msg}"[:500]}), flush=True)
        return
    load_s = time.time() - t
    for job in jobs:
        try:
            params = GenerationParams(caption=job["prompt"], lyrics="[Instrumental]", instrumental=True,
                                      duration=float(job.get("duration", 90)), thinking=False,
                                      seed=int(job.get("seed", -1)))
            config = GenerationConfig(batch_size=1, audio_format="wav")
            with tempfile.TemporaryDirectory(prefix="sb_music_") as td:
                t = time.time()
                res = generate_music(dit, LLMHandler(), params, config, save_dir=td)
                gen_s = time.time() - t
                wavs = sorted(Path(td).rglob("*.wav")) or sorted(Path(td).rglob("*.flac")) or sorted(Path(td).rglob("*.mp3"))
                if not wavs:
                    err = getattr(res, "error", None) or getattr(res, "status_message", None) or str(res)[:300]
                    print("@@" + json.dumps({"ok": False, "error": f"no audio produced: {err}"[:500]}), flush=True)
                    continue
                shutil.copy(wavs[0], job["out"])
            print("@@" + json.dumps({"ok": True, "out": job["out"], "load_s": round(load_s, 1), "gen_s": round(gen_s, 1)}), flush=True)
        except Exception as e:
            print("@@" + json.dumps({"ok": False, "error": str(e)[:500]}), flush=True)


if __name__ == "__main__":
    main()
