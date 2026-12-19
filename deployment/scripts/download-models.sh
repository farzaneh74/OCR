#!/usr/bin/env bash
# Fetch every model weight the stack needs.
#
# Run this ONCE on a machine that has internet access, then move the whole
# project directory (models/ included) to the air-gapped host. Nothing in the
# running system ever reaches the network.
#
#   ./scripts/download-models.sh            # everything
#   ./scripts/download-models.sh ocr        # just the OCR GGUFs
#   ./scripts/download-models.sh vllm       # just the structuring model
#
# The YOLO detector (best-26s.pt) is not downloaded here - it is your own
# trained checkpoint. Put it at models/best-26s.pt yourself. Nothing copies it
# into an image: docker-compose.yml bind-mounts ./models read-only into the
# `detector` service, which is the only container that loads it.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS="${ROOT}/models"
TARGET="${1:-all}"

OCR_REPO="lodrick-the-lafted/dots.mocr-gguf"
OCR_FILES=(
  "dotsmocr-1.8b-bf16.gguf"
  "mmproj-dotsmocr-bf16.gguf"
)
VLLM_REPO="Qwen/Qwen3.6-35B-A3B-FP8"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!! \033[0m %s\n' "$*"; }

# ── OCR: two GGUF files straight off the Hub ────────────────────────────────
download_ocr() {
  mkdir -p "${MODELS}/ocr"
  for file in "${OCR_FILES[@]}"; do
    local dest="${MODELS}/ocr/${file}"
    if [[ -s "${dest}" ]]; then
      log "already have ${file} ($(du -h "${dest}" | cut -f1))"
      continue
    fi
    log "downloading ${file}"
    # -c so an interrupted pull resumes instead of starting the multi-GB file
    # over; --tries because plant links are not always kind.
    wget -c --tries=5 --progress=bar:force:noscroll \
      -O "${dest}.part" \
      "https://huggingface.co/${OCR_REPO}/resolve/main/${file}?download=true"
    mv "${dest}.part" "${dest}"
    log "saved ${dest} ($(du -h "${dest}" | cut -f1))"
  done
}

# ── Structuring model: a full repo, so huggingface-cli does the work ────────
download_vllm() {
  mkdir -p "${MODELS}/vllm"
  if ! command -v huggingface-cli >/dev/null 2>&1; then
    warn "huggingface-cli not found — install it first:  pip install huggingface_hub"
    warn "skipping ${VLLM_REPO}"
    return
  fi
  # --local-dir writes a FLAT directory of files. It does NOT build the
  # `hub/models--.../snapshots/<sha>` + `refs/` tree that an offline lookup by
  # repo id needs, so the destination is named after the model and vLLM is
  # pointed straight at it as a path. Naming it `models--Qwen--...` imitated
  # the cache layout without producing it, and vLLM -- finding no such path --
  # fell through to snapshot_download and died on HFValidationError.
  local dest="${MODELS}/vllm/${VLLM_REPO##*/}"
  log "downloading ${VLLM_REPO} (this is tens of gigabytes)"
  HF_HUB_ENABLE_HF_TRANSFER=1 huggingface-cli download "${VLLM_REPO}" \
    --local-dir "${dest}" \
    --exclude "*.pth" "*.onnx"
  log "saved to ${dest}"
}

check_yolo() {
  if [[ -s "${MODELS}/best-26s.pt" ]]; then
    log "YOLO checkpoint present ($(du -h "${MODELS}/best-26s.pt" | cut -f1))"
  else
    warn "models/best-26s.pt is missing - copy your trained detector there"
    warn "the detector service will not pass its health check without it, and"
    warn "the worker waits for that health check before it starts"
  fi
}

case "${TARGET}" in
  ocr)  download_ocr ;;
  vllm) download_vllm ;;
  all)  download_ocr; download_vllm; check_yolo ;;
  *)    warn "unknown target '${TARGET}' — use: ocr | vllm | all"; exit 1 ;;
esac

log "done. Contents of ${MODELS}:"
find "${MODELS}" -maxdepth 2 -type f -printf '    %-52p %s bytes\n' 2>/dev/null | head -20
