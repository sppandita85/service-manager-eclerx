"""Ollama client wrapper.

A deliberately small seam. Nodes depend on the LLMClient protocol, never on
requests or on Ollama, so the whole suite runs against a fake with no live model
and no network. OllamaClient is the only thing in the app that speaks HTTP.
"""

from __future__ import annotations

import json
from typing import Any, Protocol, runtime_checkable

import requests

from app.config import get_settings


class LLMUnavailable(RuntimeError):
    """Raised when Ollama cannot be reached or returns an unusable response.

    Nodes catch this and fall back to deterministic behaviour rather than failing
    the run — a service manager would rather see a keyword-only match than an
    error page.
    """


@runtime_checkable
class LLMClient(Protocol):
    """What the nodes need. Implemented by OllamaClient and by test fakes."""

    def complete(self, system: str, prompt: str, temperature: float = 0.0) -> str: ...

    def complete_json(
        self, system: str, prompt: str, temperature: float = 0.0
    ) -> dict[str, Any]: ...


class OllamaClient:
    """Chat completions against a local Ollama server."""

    def __init__(
        self,
        host: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        settings = get_settings()
        self.host = (host or settings.ollama_host).rstrip("/")
        self.model = model or settings.ollama_model
        self.timeout_s = timeout_s if timeout_s is not None else settings.ollama_timeout_s

    def complete(self, system: str, prompt: str, temperature: float = 0.0) -> str:
        return self._chat(system, prompt, temperature, json_mode=False)

    def complete_json(self, system: str, prompt: str, temperature: float = 0.0) -> dict[str, Any]:
        """Ask for JSON and parse it.

        Ollama's format=json constrains generation to valid JSON, but a model can
        still return a JSON *array* or a bare string, so the result is checked to
        be an object before it is handed back.
        """
        raw = self._chat(system, prompt, temperature, json_mode=True)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LLMUnavailable(f"{self.model} returned unparseable JSON: {raw[:200]}") from exc
        if not isinstance(parsed, dict):
            raise LLMUnavailable(f"{self.model} returned {type(parsed).__name__}, expected object")
        return parsed

    def _chat(self, system: str, prompt: str, temperature: float, json_mode: bool) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {"temperature": temperature},
        }
        if json_mode:
            payload["format"] = "json"

        try:
            response = requests.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout_s)
            response.raise_for_status()
            body = response.json()
        except requests.RequestException as exc:
            raise LLMUnavailable(
                f"Cannot reach Ollama at {self.host} ({exc}). Is the `ollama` container running?"
            ) from exc
        except ValueError as exc:
            raise LLMUnavailable(f"Ollama returned a non-JSON envelope: {exc}") from exc

        content = (body.get("message") or {}).get("content", "")
        if not content.strip():
            raise LLMUnavailable(f"{self.model} returned an empty completion")
        return content

    def available_models(self) -> list[str]:
        """Model tags on the server. Used by scripts/service_check.py and the smoke
        tests to confirm the configured model is actually pulled."""
        try:
            response = requests.get(f"{self.host}/api/tags", timeout=self.timeout_s)
            response.raise_for_status()
            return [m["name"] for m in response.json().get("models", [])]
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise LLMUnavailable(f"Cannot list models at {self.host}: {exc}") from exc

    def has_model(self) -> bool:
        """True when the configured model is present, matching with or without the
        implicit ':latest' tag — `llama3.1` and `llama3.1:latest` are the same model."""
        wanted = self.model.split(":")[0]
        return any(name.split(":")[0] == wanted for name in self.available_models())


def get_llm() -> LLMClient:
    """Default client for production use. Nodes accept an injected client instead."""
    return OllamaClient()
