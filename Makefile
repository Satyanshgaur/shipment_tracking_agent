.PHONY: setup data serve-local test diag chat web eval
setup:        ; uv sync
data:         ; uv run python data/gen.py
serve-local:  ; ./scripts/serve_local.sh
test:         ; uv run pytest -q
diag:         ; uv run python -m diagnosis --all
chat:         ; set -a; [ -f .env ] && . ./.env; set +a; uv run python -m agent.chat
web:          ; set -a; [ -f .env ] && . ./.env; set +a; uv run uvicorn web.app:app --port 8000
eval:         ; set -a; [ -f .env ] && . ./.env; set +a; uv run python -m evals.run --k 3 --judge
