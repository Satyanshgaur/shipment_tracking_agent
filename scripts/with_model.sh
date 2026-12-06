#!/usr/bin/env bash
# Run a command with the model available.
#
# If the agent is configured for a local OpenAI-compatible server (the default, http://localhost:8080/v1)
# and nothing answers there, start scripts/serve_local.sh, wait until it is ready, run the command, and stop
# the server again on exit. A server that was already running, or a hosted provider set in .env, is left alone.
#
#   ./scripts/with_model.sh uv run uvicorn web.app:app --port 8000
set -uo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then set -a; . ./.env; set +a; fi
provider="${LLM_PROVIDER:-openai}"
base="${LLM_BASE_URL:-http://localhost:8080/v1}"

started=""
cleanup() { [ -n "$started" ] && kill "$started" 2>/dev/null && echo "stopped local model server"; }
trap cleanup EXIT INT TERM

is_up() { curl -s -m 2 -o /dev/null -w '%{http_code}' "${base%/}/models" | grep -q '^200$'; }

if [ "$provider" = "openai" ] && [[ "$base" =~ ^http://(localhost|127\.0\.0\.1):([0-9]+) ]]; then
  port="${BASH_REMATCH[2]}"
  # two commands starting at once must not both launch a model (6 GB GPUs fit one): check-and-start under a lock
  mkdir -p runs
  exec 9>runs/.model-start.lock
  flock 9
  if is_up; then
    echo "model server already running at $base"
  else
    mkdir -p runs
    echo "starting local model server on :$port (log: runs/llama.log) ..."
    PORT="$port" ./scripts/serve_local.sh > runs/llama.log 2>&1 &
    started=$!
    for _ in $(seq 1 120); do
      is_up && break
      if ! kill -0 "$started" 2>/dev/null; then
        echo "model server exited; last log lines:"; tail -5 runs/llama.log
        echo "continuing without it: replies will use the template (see README, 'Model')"
        started=""; break
      fi
      sleep 1
    done
    [ -n "$started" ] && is_up && echo "model server ready"
  fi
  flock -u 9
fi

"$@"
