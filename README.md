# 📖 Storybook

Paste a story → get an illustrated, narrated video book. **Everything runs locally on this Mac — no API keys, no per-use cost.**

| Step | What does it | Where |
|---|---|---|
| Split into pages | paragraphs → pages (long ones split by sentence, tiny ones merged) | `storybook/pages.py` |
| Pictures | **Z-Image Turbo** (6B, Apache-2.0) via `mflux` on Apple Silicon, 8-bit — or **FLUX.2 klein 4B** (Apache-2.0) when the page's characters have character sheets | `storybook/images.py` |
| Characters + sheets | characters saved once and reused by every story that names them; one reference picture per character (in `cast/`), passed to FLUX.2 klein so characters look the same on every page | `storybook/cast.py` |
| OpenAI pictures (optional, paid) | per story, **Pictures painted by → OpenAI GPT Image** paints with `gpt-image-2.6-sunburst` through the user's own API key (⚙️ Settings, stored in git-ignored `settings.json`); same prompt, but each sheet is its own reference (up to 10, no lineups); 2560×1440 so the Ken Burns zoom (1.12×) stays sharp; running cost per story shown in USD | `storybook/openai_images.py`, `server.py` (`_do_image`) |
| Batch repaint & picture history | tick the ○ on any pictures (or Select: all / needs repaint) → **🎨 Repaint [N] versions of each**: N = 1 replaces the picture (optionally rebuilding the video), 2–10 keeps the current one and adds versions to choose from (overnight on this Mac). Every painted version is kept in the page's history: thumbnails under the picture, click to use one, 🗑 to delete one, **keep only this one** to clear the rest. OpenAI stories paint 3 pages at a time; choosing/deleting is blocked while a job runs on the story | `server.py` (`_repaint_many`, `_do_image`, `/repaint`, `/choose`, `/versions/delete`, `/options/clear`), `static/index.html` (`selBarHtml`, `optsHtml`) |
| Reference pictures per page | under each page, **🧩 Reference pictures** shows what the next painting sends, in order (imagen 1, 2…): character sheets, lineups, story animals. ✕ leaves one out of that page (↺ puts it back), **+ Add a character** adds any saved character's sheet, **⬆ Add a picture** adds your own picture of anything (a castle, a boat) with a name. Story animals can be **replaced** with your own picture or **painted new** (all pages using them are marked for repaint). Edits are saved per page (`ref_edit`) and mark the picture for repaint; **✏️ Picture prompt** edits the words | `server.py` (`_plan_refs`, `/slides/{i}/refs`, `/creatures/replace`, `/creatures/repaint`), `static/index.html` (`refsHtml`) |
| Edit a picture | **🪄 Edit this picture** under each page: type what to change ("quita el perro café de la derecha") and how many versions; the picture in use is edited with **FLUX.2 klein's edit mode** locally (~45 s each; the picture is the only reference and everything else is asked to stay the same) or with OpenAI's edits endpoint on OpenAI stories. To add a character or a thing, also send its picture: **+ Add a character** (a saved sheet) or **⬆ Add a picture** (any picture, with a name; kept in the story's `refs/`, nothing is marked for repaint) — up to 3 extra locally, 9 on OpenAI, and the prompt says which image is which. Results are added to the page's versions (the instruction shows on hover); the picture in use stays until you pick one | `storybook/images.py` (`edit`), `storybook/openai_images.py` (`edit`), `server.py` (`_do_edit`, `/slides/{i}/edit`) |
| Character heights | optional **Height (cm)** per character (Characters page), else estimated from the age in the description (3.5 y ≈ 100 cm, 7 y ≈ 122 cm). Pictures with 2+ kids of different heights get a line like "la cabeza de Hermes Roman llega al hombro de Aitana", and each reference sheet is scaled to its character's height (feet at the bottom). FLUX klein mostly ignores both (tested on Hermes pages); kept for OpenAI | `storybook/cast.py` (`height_cm`), `storybook/promptfit.py` (`height_line`), `storybook/images.py` (`ref_image`), `server.py` (`_ref_scales`) |
| Progress card | a floating card (bottom right, every screen) shows each running/queued job: story, what it's doing, progress bar, Pause; finished/errored jobs stay briefly | `server.py` (`GET /api/jobs`), `static/index.html` (`pollJobs`) |
| Story animals | an animal named in a picture line that isn't a saved character (a raccoon, a flying fox, a panda) gets one painted reference of its own, cached in `projects/<id>/creatures/`; reference images are ordered as the scene names them — otherwise the model dresses the animal in a kid's clothes or gives a kid its tail | `server.py` (`_creature_ref`, `_scene_order`), `storybook/promptfit.py` |
| Voice | **Kokoro-82M** (Apache-2.0) — Spanish + English voices, fast. **Recorded voices**: upload 10–20 s of someone reading (🎙️ Voices) and **Chatterbox Multilingual** (MIT) narrates in that voice — Natural or Expressive; ~1–1.5 min per 30 s of story; runs in its own venv (`.venv-voice`) as a worker process | `storybook/voice.py`, `storybook/cb_worker.py` |
| Narration check | every narrated page is listened back with **Whisper** (mlx-whisper, local) and compared with the text; recorded voices that add or drop words are re-recorded automatically. Pages show ✅ checked / ⚠ differs; 🔎 **Check narration** re-checks a whole story | `storybook/voice.py` (`check_take`), `server.py` (`audit_page`) |
| Video | ffmpeg: slow zoom/pan per page, crossfades, title cover, end card | `storybook/video.py` |
| Music | 🎵 Music library: tracks uploaded or **composed locally with ACE-Step 1.5** (MIT, MLX, `.venv-music` + `vendor/ACE-Step-1.5`), each tagged with moods. **Automatic** mode splits the story into mood sections (`[Música: …]` lines, a per-page choice, or guessed from the words), picks the best-tagged track per section, crossfades between them and **ducks** the music under the narration | `storybook/music.py`, `storybook/music_worker.py` |
| Kid design | bubbly rainbow title (Luckiest Guy), small paper caption card (Fredoka) showing **one sentence at a time** while it's read, placed automatically in the calmest part of the picture (sky, ground, walls — away from the characters), colored character names, page bubbles, **read-along** word highlight timed from Kokoro's phoneme durations | `storybook/design.py` |

## Run

```bash
apps/storybook/run.sh
```

Then open http://127.0.0.1:4810 on this Mac — or, from any phone, tablet or computer on the same Wi-Fi, http://<this-mac>.local:4810 (the address is printed when it starts). There's no password, so only run it on a network you trust; `STORYBOOK_HOST=127.0.0.1 apps/storybook/run.sh` keeps it private to this Mac. (In Claude Code the launch config is named `storybook`.)

## How to use

1. **New story** → title, paste the story, pick voice (▶ to hear it) / picture style / horizontal or vertical. To choose each picture yourself, put an `[Imagen: …]` line under each page (max 4 characters per picture) — see [STORY_FORMAT.md](STORY_FORMAT.md); the app can copy a ready prompt so ChatGPT/Claude writes stories in that format.
2. **🧒 Characters** (sidebar): your characters are saved once (`Name` + how they look) and shared by every story. Any story that mentions a name uses that character — the description goes into the picture prompts of the pages they're on (all of them for group scenes like "los cuatro amigos"). A story can also add extra characters of its own. Editing a description rewrites the automatic prompts in every story and marks those pictures for repainting (hand-edited prompts are left alone).
3. **Character sheets** (optional, recommended): upload one picture per character on the Characters page. Make them anywhere — Nano Banana or ChatGPT (both can start from a photo), or a drawing. Best: one character, full body, facing forward, plain white background, in the book's style. Uploading a sheet marks that character's pages for repainting.
4. Review the pages — edit any page's text or picture prompt.
5. **Generate everything**. Narration takes seconds; pictures take roughly 30–60 s each; the video about 30 s.
6. ⏸ **Pause** stops after the current page (finished pages are kept); ▶ **Continue** picks up later. Don't like a picture? **New picture** repaints that page with a new seed. Changed text? **Re-narrate**. Then **Rebuild video only**.
7. Download the MP4.

Ending card: automatic — "Continuará..." if the story contains it, otherwise "Fin" / "The End" — or type your own.

Fonts in `fonts/` are free licenses (Luckiest Guy — Apache 2.0, Fredoka — OFL).

## Files

- `projects/<id>/` — `project.json`, `img/`, `audio/`, `final.mp4` (git-ignored)
- `voices/<id>.wav` + `voices/voices.json` — recorded voices (git-ignored)
- `music/<id>.m4a` + `music/library.json` — music library, loudness-matched (git-ignored)
- `cast/characters.json` — the saved characters; `cast/<name>.png` — character sheets (git-ignored: may be made from family photos)
- First run downloads ~20 GB of image model + ~350 MB of voice model into `~/.cache/huggingface`. After that it works offline.
- The image model takes ~10 GB of RAM while painting and is released when the queue is empty.

## Setup from scratch

```bash
brew install espeak-ng ffmpeg
python3.12 -m venv apps/storybook/.venv
apps/storybook/.venv/bin/pip install mflux==0.24.0 kokoro==0.9.4 soundfile fastapi uvicorn python-multipart
# 8-bit local copies of the picture models (download once; ~8 GB each on disk)
apps/storybook/.venv/bin/mflux-save -m z-image-turbo -q 8 --path apps/storybook/models/z-image-turbo-q8
# recorded voices (Chatterbox) — separate venv because it pins its own torch
python3.12 -m venv apps/storybook/.venv-voice
apps/storybook/.venv-voice/bin/pip install chatterbox-tts "setuptools<81"
# local music composer (ACE-Step 1.5, ~10 GB of models on first use)
git clone --depth 1 https://github.com/ace-step/ACE-Step-1.5.git apps/storybook/vendor/ACE-Step-1.5
python3.12 -m venv apps/storybook/.venv-music
apps/storybook/.venv-music/bin/pip install -e apps/storybook/vendor/ACE-Step-1.5 'vector-quantize-pytorch>=1.27.15,<1.28.0' 'transformers>=4.51.0,<4.58.0'
apps/storybook/.venv/bin/pip install pyobjc-framework-Vision pyobjc-framework-Quartz   # face detection for captions
apps/storybook/.venv/bin/mflux-save -m flux2-klein-4b -q 8 --path apps/storybook/models/flux2-klein-4b-q8
```
