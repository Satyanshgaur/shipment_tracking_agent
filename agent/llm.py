"""One small adapter so the agent runs on a local model or any hosted one.

Configured by environment variables (see .env.example):
  LLM_PROVIDER   openai (default; any OpenAI-compatible server: llama.cpp, Ollama, vLLM, OpenAI)
                 | anthropic (official SDK: uv sync --extra anthropic)
  LLM_BASE_URL   default http://localhost:8080/v1 (scripts/serve_local.sh)
  LLM_MODEL      default local-qwen (openai) / claude-opus-5-5 (anthropic)
  LLM_API_KEY    optional for local servers; ANTHROPIC_API_KEY for anthropic
The judge reads the same variables with a JUDGE_ prefix, falling back to LLM_*.
"""

import json
import os
from dataclasses import dataclass

import httpx


@dataclass
class LLM:
    provider: str
    model: str
    base_url: str
    api_key: str | None

    @classmethod
    def from_env(cls, prefix: str = "LLM") -> "LLM":
        get = lambda k, d=None: os.environ.get(f"{prefix}_{k}") or os.environ.get(f"LLM_{k}") or d
        provider = get("PROVIDER", "openai")
        default_model = "claude-opus-5-5" if provider == "anthropic" else "local-qwen"
        return cls(provider=provider, model=get("MODEL", default_model),
                   base_url=get("BASE_URL", "http://localhost:8080/v1"), api_key=get("API_KEY"))

    def describe(self) -> str:
        return f"{self.provider}:{self.model}"

    def ping(self) -> str | None:
        """None if the model looks reachable, else a short reason (for the UI / chat banner)."""
        if self.provider == "anthropic":
            return None
        try:
            httpx.get(f"{self.base_url.rstrip('/')}/models", timeout=1.5,
                      headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})
            return None
        except httpx.HTTPError:
            return f"model unreachable at {self.base_url}: replies will use the template until it is up"

    def json(self, system: str, user: str, schema: dict, max_tokens: int = 1200, temperature: float = 0.3) -> dict:
        """One call that must return a JSON object matching `schema`."""
        text = self._anthropic(system, user, schema, max_tokens) if self.provider == "anthropic" \
            else self._openai(system, user, schema, max_tokens, temperature)
        return json.loads(text)

    def _openai(self, system, user, schema, max_tokens, temperature) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            # constrained decoding: even a 4B model cannot break the output format
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "reply", "strict": True, "schema": schema}},
        }
        r = httpx.post(f"{self.base_url.rstrip('/')}/chat/completions", json=body, headers=headers, timeout=180)
        if r.status_code >= 400:   # keep the server's own reason (e.g. "request exceeds context size")
            raise RuntimeError(f"model server returned {r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"]["content"]

    def _anthropic(self, system, user, schema, max_tokens) -> str:
        import anthropic  # optional dependency

        client = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        resp = client.messages.create(
            model=self.model,
            max_tokens=max(max_tokens, 4000),
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("model refused")
        return next(b.text for b in resp.content if b.type == "text")
