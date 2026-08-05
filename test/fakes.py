"""Test doubles for the LLM.

Kept in their own module rather than in conftest so test modules can import them
directly. `test/` deliberately has no __init__.py — a top-level `test` package
would shadow the standard library's — so pytest's rootdir handling puts this
directory on sys.path and `from fakes import ...` resolves.
"""

from __future__ import annotations

from typing import Any


class FakeLLM:
    """Records what it was asked and returns whatever it was configured with."""

    DEFAULT_JSON = {
        "problem_statement": "The printer is offline and documents will not print.",
        "search_terms": ["printer", "offline", "queue", "printing", "documents"],
    }

    def __init__(
        self,
        json_response: dict[str, Any] | None = None,
        text_response: str = "Hello, here are the steps to resolve your issue.",
    ) -> None:
        self.json_response = dict(self.DEFAULT_JSON) if json_response is None else json_response
        self.text_response = text_response
        self.calls: list[dict[str, Any]] = []

    def complete(self, system: str, prompt: str, temperature: float = 0.0) -> str:
        self.calls.append({"kind": "text", "system": system, "prompt": prompt})
        return self.text_response

    def complete_json(self, system: str, prompt: str, temperature: float = 0.0) -> dict[str, Any]:
        self.calls.append({"kind": "json", "system": system, "prompt": prompt})
        return self.json_response


class BrokenLLM:
    """Fails the way a stopped Ollama container fails."""

    def __init__(self, message: str = "connection refused") -> None:
        self.message = message
        self.calls: list[dict[str, Any]] = []

    def complete(self, system: str, prompt: str, temperature: float = 0.0) -> str:
        from app.agent.llm import LLMUnavailable

        self.calls.append({"kind": "text", "system": system, "prompt": prompt})
        raise LLMUnavailable(self.message)

    def complete_json(self, system: str, prompt: str, temperature: float = 0.0) -> dict[str, Any]:
        from app.agent.llm import LLMUnavailable

        self.calls.append({"kind": "json", "system": system, "prompt": prompt})
        raise LLMUnavailable(self.message)
