#!/usr/bin/env bash
# Studio server job: makes all the clips for one video.
#
#   bash run_server.sh            run it now (on a machine with the GPU)
#   sbatch studio_job.sbatch      or queue it on a Slurm cluster
#
# If ComfyUI is already running, it's used as it is. Otherwise this script
# starts it, runs the job, and stops it again. Edit the settings below once
# if it can't find your ComfyUI.

# ---------------------------------------------------------------- settings --
COMFYUI_DIR="${COMFYUI_DIR:-}"     # folder with ComfyUI's main.py (found automatically if empty)
COMFYUI_PYTHON="${COMFYUI_PYTHON:-}"   # python that runs ComfyUI (found automatically if empty)
PORT="${PORT:-8188}"
EXTRA_ARGS="${EXTRA_ARGS:-}"       # extra ComfyUI options, e.g. --highvram
# ---------------------------------------------------------------------------

cd "$(dirname "$0")"
HERE="$(pwd)"
URL="http://127.0.0.1:${PORT}"
RUNNER_PY="$(command -v python3 || command -v python)"

if [ -z "$COMFYUI_DIR" ]; then
  for d in "$HOME/ComfyUI" "$HOME/comfyui" /workspace/ComfyUI /opt/ComfyUI "$HOME"/*/ComfyUI "$HOME"/*/*/ComfyUI; do
    if [ -f "$d/main.py" ]; then COMFYUI_DIR="$d"; break; fi
  done
fi

started=""
if curl -s -o /dev/null --max-time 3 "$URL/system_stats"; then
  echo "Using the ComfyUI that's already running on port $PORT."
else
  if [ -z "$COMFYUI_DIR" ] || [ ! -f "$COMFYUI_DIR/main.py" ]; then
    echo "ERROR: ComfyUI isn't running and I can't find it."
    echo "Edit COMFYUI_DIR at the top of run_server.sh (the folder that has main.py)."
    exit 1
  fi
  if [ -z "$COMFYUI_PYTHON" ]; then
    for p in "$COMFYUI_DIR/venv/bin/python" "$COMFYUI_DIR/.venv/bin/python" "$COMFYUI_DIR/../venv/bin/python"; do
      if [ -x "$p" ]; then COMFYUI_PYTHON="$p"; break; fi
    done
    COMFYUI_PYTHON="${COMFYUI_PYTHON:-$RUNNER_PY}"
  fi
  echo "Starting ComfyUI from $COMFYUI_DIR on port $PORT..."
  "$COMFYUI_PYTHON" "$COMFYUI_DIR/main.py" --listen 127.0.0.1 --port "$PORT" \
      --disable-auto-launch $EXTRA_ARGS > "$HERE/comfyui.log" 2>&1 &
  started=$!
  trap '[ -n "$started" ] && kill $started 2>/dev/null' EXIT
fi

"$RUNNER_PY" "$HERE/studio_server_run.py" --server "$URL"
status=$?
if [ $status -ne 0 ] && [ -n "$started" ]; then
  echo "(ComfyUI's own log is in $HERE/comfyui.log)"
fi
exit $status
