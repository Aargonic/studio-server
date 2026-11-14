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
# Several GPUs: Studio submits this file once per GPU (STUDIO_GPUS = how many in all, STUDIO_RUN = the
# same name for all of them). The copies share this folder and split the work (see studio_team.py).
# On a node with more than one GPU, one job uses them all, each with its own ComfyUI.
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
  # Remember the node for a day, so Studio's next jobs ask Slurm not to use it (see cluster.py)
  echo "$(date +%s) ${SLURMD_NODENAME:-$(hostname -s)}" >> "$(dirname "$WORK")/bad_nodes.txt" 2>/dev/null || true
  echo "ERROR: this node ($(hostname), partition ${SLURM_JOB_PARTITION:-?}) doesn't have the ComfyUI module" \
       "$COMFY_MODULE - use bigbatch, or ask the cluster admins to install ComfyUI on this partition" >&2
  exit 1
}
IMAGE=${IMAGE:-${COMFYUI_SIF:-}}
[[ -r "$IMAGE" ]] || { echo "ERROR: Container is not readable: '$IMAGE'" >&2; exit 1; }
[[ -d "$MODELS" ]] || { echo "ERROR: models folder not found: $MODELS (run: bash download_models.sh)" >&2; exit 1; }

# One ComfyUI and one runner per GPU on this node, never more than Studio asked for.
NGPU=$(nvidia-smi -L 2>/dev/null | grep -c '^GPU ' || true)
if ! [[ "$NGPU" =~ ^[0-9]+$ && "$NGPU" -ge 1 ]]; then
  # A node whose graphics card has dropped out would make the clips on its processor, hundreds of times slower
  echo "ERROR: this node ($(hostname)) has no working GPU right now (nvidia-smi finds none) - stopping this job." >&2
  echo "ERROR: no working GPU on $(hostname) - this job stops; any other GPUs on this video carry on"
  # Remember the node for a day, so Studio's next jobs ask Slurm not to use it (see cluster.py)
  echo "$(date +%s) ${SLURMD_NODENAME:-$(hostname -s)}" >> "$(dirname "$WORK")/bad_nodes.txt" 2>/dev/null || true
  exit 1
fi
WANT=${STUDIO_GPUS:-1}
[[ "$WANT" =~ ^[0-9]+$ && "$WANT" -ge 1 ]] || WANT=1
(( NGPU > WANT )) && NGPU=$WANT
echo "ComfyUI image: $IMAGE"
echo "Model directory: $MODELS"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null || true
(( NGPU > 1 )) && echo "Using $NGPU GPUs on this node"

COMFY_PIDS=()
trap 'kill "${COMFY_PIDS[@]}" 2>/dev/null || true' EXIT
gpu_dir() { if (( NGPU > 1 )); then echo "$OUT/gpu$1"; else echo "$OUT"; fi; }

for (( g = 0; g < NGPU; g++ )); do
  D=$(gpu_dir "$g")
  # Keep all writable ComfyUI directories isolated per Slurm job (and per GPU).
  mkdir -p "$D/comfy_input" "$D/comfy_output" "$D/comfy_temp" "$D/comfy_user"
  # Start ComfyUI headlessly on the allocated node; bind only to loopback.
  (
    if (( NGPU > 1 )); then export CUDA_VISIBLE_DEVICES=$g APPTAINERENV_CUDA_VISIBLE_DEVICES=$g; fi
    exec apptainer exec --nv \
      --bind "$MODELS:/opt/ComfyUI/models:ro" \
      --bind "$D/comfy_input:/opt/ComfyUI/input" \
      --bind "$D/comfy_output:/opt/ComfyUI/output" \
      --bind "$D/comfy_temp:/opt/ComfyUI/temp" \
      --bind "$D/comfy_user:/opt/ComfyUI/user" \
      "$IMAGE" python /opt/ComfyUI/main.py --listen 127.0.0.1 --port "$(( PORT + g ))" \
          --disable-auto-launch --dont-print-server
  ) > "$D/comfyui.log" 2>&1 &
  COMFY_PIDS+=($!)
done

# Make every scene (host Python, standard library only); resumes if run again.
RUN_PIDS=()
for (( g = 0; g < NGPU; g++ )); do
  WID="${SLURM_JOB_ID:-0}"
  (( NGPU > 1 )) && WID="${WID}_g$g"
  STUDIO_WORKER_ID="$WID" python3 "$WORK/studio_server_run.py" --server "http://127.0.0.1:$(( PORT + g ))" &
  RUN_PIDS+=($!)
done
status=0
for pid in "${RUN_PIDS[@]}"; do
  wait "$pid"; s=$?
  (( s > status )) && status=$s
done

for (( g = 0; g < NGPU; g++ )); do
  D=$(gpu_dir "$g")
  if [[ $status -ne 0 ]]; then
    echo "--- last lines of ComfyUI's log ($D/comfyui.log) ---"
    tail -n 30 "$D/comfyui.log"
  else
    rm -rf "$D/comfy_input" "$D/comfy_output" "$D/comfy_temp"   # clips are in studio_results.zip
  fi
done
nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv 2>/dev/null || true
echo "=== Exit: $(date), status $status ==="
exit $status
