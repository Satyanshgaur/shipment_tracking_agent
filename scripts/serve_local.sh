#!/usr/bin/env bash
# Local model for the agent: llama.cpp server with an OpenAI-compatible API on :8080.
# Override with LLAMA_SERVER=/path/to/llama-server MODEL=/path/to/model.gguf
set -euo pipefail
LLAMA_SERVER="${LLAMA_SERVER:-$HOME/build/llama.cpp/build/bin/llama-server}"
MODEL="${MODEL:-$HOME/models/qwen3.5-4b/Qwen3.5-4B-Q4_K_M.gguf}"
exec "$LLAMA_SERVER" -m "$MODEL" --port "${PORT:-8080}" -ngl 99 -c 16384 -np 2 \
  --reasoning off --jinja --alias local-qwen
