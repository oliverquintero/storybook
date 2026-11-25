#!/bin/zsh
# Start Storybook at http://127.0.0.1:4810 — also reachable from the local network (http://<this-mac>.local:4810).
# To keep it private to this Mac: STORYBOOK_HOST=127.0.0.1 ./run.sh
cd "$(dirname "$0")"
export PYTORCH_ENABLE_MPS_FALLBACK=1 TOKENIZERS_PARALLELISM=false
exec .venv/bin/python server.py
