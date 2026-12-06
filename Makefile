.PHONY: setup data serve-local test diag chat web eval
# chat, web and eval start the local model server if it isn't running (and stop it on exit);
# a hosted provider configured in .env is used as is. See scripts/with_model.sh.
setup:        ; uv sync
data:         ; uv run python data/gen.py
serve-local:  ; ./scripts/serve_local.sh
test:         ; uv run pytest -q
diag:         ; uv run python -m diagnosis --all
chat:         ; ./scripts/with_model.sh uv run python -m agent.chat
web:
	@if curl -s -m 1 -o /dev/null localhost:8000; then \
	  echo "port 8000 is already in use (an earlier 'make web' still running?). Stop it with Ctrl-C, then rerun."; \
	  exit 1; fi
	./scripts/with_model.sh uv run uvicorn web.app:app --port 8000
eval:         ; ./scripts/with_model.sh uv run python -m evals.run --k 3 --judge
