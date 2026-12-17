#!/usr/bin/env bash
# Start a local LLM on ONE GPU for a PAI provider of kind `local` (llm_providers.<id>.kind: local).
#
#   scripts/run_llm_local.sh            # vLLM if installed, else Ollama
#   scripts/run_llm_local.sh vllm
#   scripts/run_llm_local.sh ollama
#   scripts/run_llm_local.sh --print-config   # only print the PAI settings to use
#
# Environment overrides:
#   GPU=0                       GPU index (default: the one with the most free memory)
#   MODEL=Qwen/Qwen3-32B-AWQ    vLLM model (Hugging Face id)         | Ollama: OLLAMA_MODEL=qwen3:32b
#   PORT=8001                   vLLM port                            | Ollama: always 11434
#   MAX_LEN=16384               vLLM context length (smaller = less KV-cache memory)
#   GPU_UTIL=0.90               vLLM fraction of the GPU it may use
#   THINKING=false              vLLM server default for Qwen3 "thinking" (true = think before answering). PAI sends its own
#                               choice with every request (Settings: llm_providers.<id>.thinking), this is for other clients.
#   VLLM_API_KEY=...            optional; then set LLM_PROVIDERS__LOCAL__API_KEY to the same value in .env
#
# vLLM is not a PAI dependency (it is large and CUDA-specific): `pip install vllm` in its own venv, or put
# VLLM_BIN=/path/to/vllm. Tool calling is enabled because the planner and agents need it.
set -euo pipefail

BACKEND="${1:-auto}"
MODEL="${MODEL:-Qwen/Qwen3-32B-AWQ}"
OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3:32b}"
PORT="${PORT:-8001}"
MAX_LEN="${MAX_LEN:-16384}"
GPU_UTIL="${GPU_UTIL:-0.90}"
THINKING="${THINKING:-false}"
VLLM_BIN="${VLLM_BIN:-vllm}"

pick_gpu() {
  if [[ -n "${GPU:-}" ]]; then echo "$GPU"; return; fi
  if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits \
      | sort -t, -k2 -n -r | head -1 | cut -d, -f1 | tr -d ' '
  else
    echo 0
  fi
}

print_config() {
  local base name
  if [[ "$1" == ollama ]]; then base="http://localhost:11434/v1"; name="$OLLAMA_MODEL"
  else base="http://localhost:${PORT}/v1"; name="$MODEL"; fi
  cat <<CFG

Add this provider in Settings > llm_providers (or config/overrides.yaml, then POST /system/reload), point the routes
you want at it in Settings > llm_routes (every route is {provider: my_gpu, model: "$name"}), and add "$name" to
config/models.yaml (provider: local, tool_use: enabled, price 0) if it is not there:

llm_providers: {my_gpu: {kind: local, base_url: "$base", models: ["$name"]}}

CFG
}

if [[ "$BACKEND" == "--print-config" ]]; then
  print_config vllm; exit 0
fi
if [[ "$BACKEND" == auto ]]; then
  if command -v "$VLLM_BIN" >/dev/null 2>&1; then BACKEND=vllm
  elif command -v ollama >/dev/null 2>&1; then BACKEND=ollama
  else echo "Neither vllm nor ollama found. Install one (see the header of this script)." >&2; exit 1; fi
fi

GPU_ID="$(pick_gpu)"
echo "Backend: $BACKEND   GPU: $GPU_ID"
print_config "$BACKEND"

case "$BACKEND" in
  vllm)
    command -v "$VLLM_BIN" >/dev/null 2>&1 || { echo "vllm not found: pip install vllm, or set VLLM_BIN" >&2; exit 1; }
    args=(serve "$MODEL" --host 127.0.0.1 --port "$PORT" --max-model-len "$MAX_LEN"
          --gpu-memory-utilization "$GPU_UTIL" --enable-auto-tool-choice --tool-call-parser hermes)
    [[ -n "${VLLM_API_KEY:-}" ]] && args+=(--api-key "$VLLM_API_KEY")
    # Qwen3 thinks by default; strip it from `content` so it never leaks into replies.
    if [[ "$MODEL" == *Qwen3* ]]; then
      args+=(--reasoning-parser qwen3 --default-chat-template-kwargs "{\"enable_thinking\": $THINKING}")
    fi
    CUDA_VISIBLE_DEVICES="$GPU_ID" exec "$VLLM_BIN" "${args[@]}"
    ;;
  ollama)
    command -v ollama >/dev/null 2>&1 || { echo "ollama not found: https://ollama.com" >&2; exit 1; }
    # Ollama must be started on the chosen GPU; reuse a running server only if it is already there.
    if curl -fs http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
      echo "An Ollama server is already running; it keeps its own GPU choice (stop it to use GPU $GPU_ID)."
      ollama pull "$OLLAMA_MODEL"
      echo "Ready: $OLLAMA_MODEL at http://localhost:11434/v1"
      exit 0
    fi
    ollama_pid=
    trap '[[ -n "$ollama_pid" ]] && kill "$ollama_pid" 2>/dev/null || true' EXIT INT TERM
    CUDA_VISIBLE_DEVICES="$GPU_ID" ollama serve & ollama_pid=$!
    for _ in $(seq 1 30); do curl -fs http://127.0.0.1:11434/api/version >/dev/null 2>&1 && break; sleep 1; done
    ollama pull "$OLLAMA_MODEL"
    echo "Ready: $OLLAMA_MODEL at http://localhost:11434/v1 (Ctrl+C stops the server)"
    wait "$ollama_pid"
    ;;
  *) echo "Unknown backend '$BACKEND' (vllm | ollama | auto | --print-config)" >&2; exit 2 ;;
esac
