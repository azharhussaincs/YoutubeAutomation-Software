#!/usr/bin/env bash
# Installs Studio's optional local AI runtimes in user space (no sudo) under $STUDIO_RUNTIMES
# (default ~/studio-runtimes). Every download is from an official source and is a safetensors, ONNX or
# CTranslate2 file (no pickled checkpoints). Re-running resumes partial downloads and skips finished ones.
#
#   scripts/setup-local-runtimes.sh audio      # Kokoro-82M TTS + faster-whisper (word timestamps)  ~0.9 GB
#   scripts/setup-local-runtimes.sh comfyui    # ComfyUI (CPU PyTorch) + SD 1.5 fp16 + LCM-LoRA       ~3.8 GB
#   scripts/setup-local-runtimes.sh ipadapter  # IP-Adapter node + SD1.5 adapter + CLIP-ViT-H encoder ~2.6 GB
#   scripts/setup-local-runtimes.sh vision     # ollama pull moondream                                  ~1.7 GB
#
# Licences: Kokoro-82M Apache-2.0 · Whisper/faster-whisper MIT · SD 1.5 CreativeML OpenRAIL-M ·
# LCM-LoRA OpenRAIL++ · IP-Adapter Apache-2.0 · CLIP ViT-H MIT · moondream Apache-2.0 · ComfyUI GPL-3.0.
set -euo pipefail

ROOT="${STUDIO_RUNTIMES:-$HOME/studio-runtimes}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HF="https://huggingface.co"
mkdir -p "$ROOT"

fetch() {  # fetch URL DEST — resumable, fails on HTTP errors, atomic rename
  local url="$1" dest="$2"
  if [[ -s "$dest" ]]; then echo "  ok   $(basename "$dest")"; return; fi
  mkdir -p "$(dirname "$dest")"
  echo "  get  $(basename "$dest")"
  curl -fL --retry 5 --retry-delay 5 -C - -o "$dest.part" "$url"
  mv "$dest.part" "$dest"
}

audio() {
  echo "== audio runtime -> $ROOT/audio"
  local d="$ROOT/audio"
  [[ -d "$d/venv" ]] || uv venv --python 3.12 "$d/venv"
  VIRTUAL_ENV="$d/venv" uv pip install --python "$d/venv/bin/python" -r "$REPO/runtimes/audio_server/requirements.txt"
  fetch "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx" "$d/models/kokoro/kokoro-v1.0.onnx"
  fetch "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin" "$d/models/kokoro/voices-v1.0.bin"
  for f in config.json model.bin tokenizer.json vocabulary.txt; do
    fetch "$HF/Systran/faster-whisper-small/resolve/main/$f" "$d/models/whisper-small/$f"
  done
}

comfyui() {
  echo "== ComfyUI -> $ROOT/ComfyUI"
  local d="$ROOT/ComfyUI"
  [[ -d "$d/.git" ]] || git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git "$d"
  [[ -d "$d/venv" ]] || uv venv --python 3.12 "$d/venv"
  uv pip install --python "$d/venv/bin/python" torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cpu
  uv pip install --python "$d/venv/bin/python" -r "$d/requirements.txt"
  fetch "$HF/Comfy-Org/stable-diffusion-1.5/resolve/main/v1-5-pruned-emaonly-fp16.safetensors" \
        "$d/models/checkpoints/v1-5-pruned-emaonly-fp16.safetensors"
  fetch "$HF/latent-consistency/lcm-lora-sdv1-5/resolve/main/pytorch_lora_weights.safetensors" \
        "$d/models/loras/lcm-lora-sdv1-5.safetensors"
}

ipadapter() {
  echo "== IP-Adapter -> $ROOT/ComfyUI"
  local d="$ROOT/ComfyUI"
  [[ -d "$d" ]] || { echo "install comfyui first"; exit 1; }
  [[ -d "$d/custom_nodes/ComfyUI_IPAdapter_plus/.git" ]] || \
    git clone --depth 1 https://github.com/cubiq/ComfyUI_IPAdapter_plus.git "$d/custom_nodes/ComfyUI_IPAdapter_plus"
  fetch "$HF/h94/IP-Adapter/resolve/main/models/ip-adapter_sd15.safetensors" "$d/models/ipadapter/ip-adapter_sd15.safetensors"
  fetch "$HF/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors" \
        "$d/models/clip_vision/CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
}

vision() {
  echo "== vision model (Ollama)"
  ollama pull moondream
}

for part in "${@:-audio comfyui ipadapter vision}"; do
  for p in $part; do "$p"; done
done
echo "done"
