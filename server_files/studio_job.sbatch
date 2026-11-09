#!/usr/bin/env bash
#SBATCH --job-name=studio
#SBATCH --partition=bigbatch
#SBATCH --output=studio_job_%j.out
#
# Studio server job - makes every scene's clip (and upscales/smooths it).
#
#   sbatch studio_job.sbatch                         24 GB GPU (bigbatch)
#   sbatch --partition=biggpu studio_job.sbatch      2x 48 GB GPUs (needs ComfyUI installed there)
#   (batch has 12 GB: too small for Wan 2.2 14B)
#
# Watch it:  squeue -u $USER      tail -f studio_job_*.out
#
# Starts ComfyUI exactly like slurm_wan21_t2v.sbatch: the cluster's ComfyUI
# module/container, models from $HOME/comfy/models (read-only), and the
# writable ComfyUI folders kept per job.
set -uo pipefail

COMFY_MODULE=${COMFY_MODULE:-comfyui/comfyui-0.39.0-cu128-00}
MODELS=${MODELS:-$HOME/comfy/models}
WORK=${SLURM_SUBMIT_DIR:-$PWD}
cd "$WORK"
OUT="$WORK/comfy_run-${SLURM_JOB_ID:-0}"
PORT=$((8188 + ${SLURM_JOB_ID:-0} % 1000))

echo "=== Studio job ${SLURM_JOB_ID:-} on $(hostname), partition ${SLURM_JOB_PARTITION:-?}, $(date) ==="

# The module supplies COMFYUI_SIF pointing to the centrally installed image.
if ! type module >/dev/null 2>&1 && [[ -r /etc/profile.d/lmod.sh ]]; then
  # shellcheck disable=SC1091
  source /etc/profile.d/lmod.sh
fi
if ! type module >/dev/null 2>&1; then
  echo 'ERROR: Lmod "module" command is unavailable in this Slurm job.' >&2
  exit 1
fi
module load "$COMFY_MODULE" || {
  echo "ERROR: this node ($(hostname), partition ${SLURM_JOB_PARTITION:-?}) doesn't have the ComfyUI module" \
       "$COMFY_MODULE - use bigbatch, or ask the cluster admins to install ComfyUI on this partition" >&2
  exit 1
}
IMAGE=${IMAGE:-${COMFYUI_SIF:-}}
[[ -r "$IMAGE" ]] || { echo "ERROR: Container is not readable: '$IMAGE'" >&2; exit 1; }
[[ -d "$MODELS" ]] || { echo "ERROR: models folder not found: $MODELS (run: bash download_models.sh)" >&2; exit 1; }

# Keep all writable ComfyUI directories isolated per Slurm job.
mkdir -p "$OUT/comfy_input" "$OUT/comfy_output" "$OUT/comfy_temp" "$OUT/comfy_user"
echo "ComfyUI image: $IMAGE"
echo "Model directory: $MODELS"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null || true

# Start ComfyUI headlessly on the allocated node; bind only to loopback.
apptainer exec --nv \
  --bind "$MODELS:/opt/ComfyUI/models:ro" \
  --bind "$OUT/comfy_input:/opt/ComfyUI/input" \
  --bind "$OUT/comfy_output:/opt/ComfyUI/output" \
  --bind "$OUT/comfy_temp:/opt/ComfyUI/temp" \
  --bind "$OUT/comfy_user:/opt/ComfyUI/user" \
  "$IMAGE" python /opt/ComfyUI/main.py --listen 127.0.0.1 --port "$PORT" \
      --disable-auto-launch --dont-print-server > "$OUT/comfyui.log" 2>&1 &
COMFY_PID=$!
trap 'kill "$COMFY_PID" 2>/dev/null || true' EXIT

# Make every scene (host Python, standard library only); resumes if run again.
python3 "$WORK/studio_server_run.py" --server "http://127.0.0.1:$PORT"
status=$?

if [[ $status -ne 0 ]]; then
  echo "--- last lines of ComfyUI's log ($OUT/comfyui.log) ---"
  tail -n 30 "$OUT/comfyui.log"
else
  rm -rf "$OUT/comfy_input" "$OUT/comfy_output" "$OUT/comfy_temp"   # clips are in studio_results.zip
fi
nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv 2>/dev/null || true
echo "=== Exit: $(date), status $status ==="
exit $status
