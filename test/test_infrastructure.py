"""Config loading, the connection pool's failure behaviour, and the Ollama client.

The Ollama client is tested against a stubbed `requests`, so these stay unit tests —
nothing here contacts a live model. What matters is the failure handling: every path
that raises LLMUnavailable is a path where a node falls back instead of the request
failing, so each one needs to actually raise it.
"""

from __future__ import annotations

import dataclasses
import json

import pytest
import requests

from app.agent import llm as llm_module
from app.agent.llm import LLMClient, LLMUnavailable, OllamaClient, get_llm
from app.config import Settings, get_settings, load_settings
from app.db import connection as db_connection

# --- config ----------------------------------------------------------------


@pytest.mark.unit
def test_settings_are_frozen():
    """Settings is loaded once and shared; a caller mutating it would silently
    change behaviour for everything downstream."""
    with pytest.raises(dataclasses.FrozenInstanceError):
        get_settings().ollama_model = "something-else"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@localhost:5432/service_manager_eclerx", "service_manager_eclerx"),
        ("postgresql://u:p@localhost:5432/db?sslmode=require", "db"),
    ],
)
def test_database_name_is_derived_from_the_url(url, expected):
    settings = Settings(
        database_url=url,
        admin_database_url=url,
        postgres_container="postgres",
        ollama_host="http://localhost:11434",
        ollama_model="llama3.1",
        ollama_timeout_s=1.0,
        match_threshold=0.1,
        search_top_n=3,
        search_weight_fts=0.5,
        search_weight_keyword=0.3,
        search_weight_trgm=0.2,
        search_trgm_min=0.5,
        streamlit_port=8501,
        streamlit_health_path="/_stcore/health",
    )
    assert settings.database_name == expected


@pytest.mark.unit
def test_health_url_is_built_from_the_port_and_path():
    assert get_settings().health_url.endswith("/_stcore/health")
    assert str(get_settings().streamlit_port) in get_settings().health_url


@pytest.mark.unit
def test_a_variable_with_no_default_raises_a_named_error(monkeypatch):
    from app.config import _get

    monkeypatch.delenv("DEFINITELY_NOT_SET", raising=False)
    with pytest.raises(RuntimeError, match="DEFINITELY_NOT_SET"):
        _get("DEFINITELY_NOT_SET")


@pytest.mark.unit
def test_load_settings_supplies_a_default_for_every_variable(monkeypatch):
    """Nothing in .env.example may be mandatory — a fresh checkout with no .env must
    still import, otherwise the CI job fails before it can report anything useful."""
    for name in (
        "DATABASE_URL",
        "ADMIN_DATABASE_URL",
        "POSTGRES_CONTAINER",
        "OLLAMA_HOST",
        "OLLAMA_MODEL",
        "OLLAMA_TIMEOUT_S",
        "MATCH_THRESHOLD",
        "SEARCH_TOP_N",
        "SEARCH_WEIGHT_FTS",
        "SEARCH_WEIGHT_KEYWORD",
        "SEARCH_WEIGHT_TRGM",
        "SEARCH_TRGM_MIN",
        "STREAMLIT_PORT",
        "STREAMLIT_HEALTH_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = load_settings()

    assert settings.database_url.endswith("service_manager_eclerx")
    assert settings.ollama_model == "llama3.1"
    assert settings.streamlit_port == 8501


@pytest.mark.unit
def test_search_weights_sum_to_one():
    settings = get_settings()
    total = (
        settings.search_weight_fts + settings.search_weight_keyword + settings.search_weight_trgm
    )
    assert total == pytest.approx(1.0), "the combined match_score would not be bounded by 1"


# --- connection ------------------------------------------------------------


@pytest.mark.db
def test_unreachable_database_raises_a_named_error(monkeypatch):
    """The UI shows this message verbatim, so it has to name the service and say
    what to do, not leak a psycopg stack trace."""
    db_connection.close_pool()
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:59999/nope")
    get_settings.cache_clear()

    try:
        with pytest.raises(db_connection.DatabaseUnavailable) as excinfo:
            with db_connection.get_conn():
                pass
        message = str(excinfo.value)
        assert "Cannot reach Postgres" in message
        assert "postgres" in message
    finally:
        db_connection.close_pool()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.db
def test_close_pool_is_safe_to_call_twice():
    db_connection.close_pool()
    db_connection.close_pool()


# --- Ollama client ---------------------------------------------------------


class _StubResponse:
    def __init__(self, payload, status_code=200, raise_for_status=None):
        self._payload = payload
        self.status_code = status_code
        self._raise = raise_for_status
        self.text = json.dumps(payload) if isinstance(payload, dict) else str(payload)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self._raise:
            raise self._raise


def _chat_payload(content: str) -> dict:
    return {"message": {"role": "assistant", "content": content}}


@pytest.mark.unit
def test_ollama_client_is_configured_from_settings():
    client = OllamaClient()
    settings = get_settings()
    assert client.model == settings.ollama_model
    assert client.host == settings.ollama_host.rstrip("/")
    assert client.timeout_s == settings.ollama_timeout_s


@pytest.mark.unit
def test_explicit_arguments_override_settings():
    client = OllamaClient(host="http://example:1/", model="other", timeout_s=3)
    assert client.host == "http://example:1", "a trailing slash would double up in the URL"
    assert client.model == "other"
    assert client.timeout_s == 3


@pytest.mark.unit
def test_the_client_satisfies_the_protocol_the_nodes_depend_on():
    assert isinstance(OllamaClient(), LLMClient)
    assert isinstance(get_llm(), OllamaClient)


@pytest.mark.unit
def test_complete_returns_the_message_content(monkeypatch):
    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured.update(url=url, json=json, timeout=timeout)
        return _StubResponse(_chat_payload("the draft"))

    monkeypatch.setattr(llm_module.requests, "post", fake_post)

    assert OllamaClient().complete("sys", "user") == "the draft"
    assert captured["url"].endswith("/api/chat")
    assert captured["json"]["messages"][0] == {"role": "system", "content": "sys"}
    assert captured["json"]["stream"] is False
    assert "format" not in captured["json"], "plain completions must not force JSON mode"


@pytest.mark.unit
def test_complete_json_parses_an_object_and_requests_json_mode(monkeypatch):
    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured.update(json=json)
        return _StubResponse(_chat_payload('{"problem_statement": "x", "search_terms": ["a"]}'))

    monkeypatch.setattr(llm_module.requests, "post", fake_post)

    result = OllamaClient().complete_json("sys", "user")

    assert result == {"problem_statement": "x", "search_terms": ["a"]}
    assert captured["json"]["format"] == "json"


@pytest.mark.unit
def test_complete_json_rejects_unparseable_output(monkeypatch):
    monkeypatch.setattr(
        llm_module.requests, "post", lambda *a, **k: _StubResponse(_chat_payload("not json at all"))
    )
    with pytest.raises(LLMUnavailable, match="unparseable JSON"):
        OllamaClient().complete_json("sys", "user")


@pytest.mark.unit
def test_complete_json_rejects_a_json_array(monkeypatch):
    """format=json constrains output to valid JSON, not to an object."""
    monkeypatch.setattr(
        llm_module.requests, "post", lambda *a, **k: _StubResponse(_chat_payload('["a", "b"]'))
    )
    with pytest.raises(LLMUnavailable, match="expected object"):
        OllamaClient().complete_json("sys", "user")


@pytest.mark.unit
def test_a_connection_error_names_the_host_and_the_container(monkeypatch):
    def fake_post(*args, **kwargs):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(llm_module.requests, "post", fake_post)

    with pytest.raises(LLMUnavailable) as excinfo:
        OllamaClient().complete("sys", "user")

    assert "Cannot reach Ollama" in str(excinfo.value)
    assert "ollama" in str(excinfo.value)


@pytest.mark.unit
def test_a_timeout_becomes_llm_unavailable(monkeypatch):
    """The nodes only catch LLMUnavailable; a raw Timeout would fail the request."""

    def fake_post(*args, **kwargs):
        raise requests.Timeout("timed out")

    monkeypatch.setattr(llm_module.requests, "post", fake_post)

    with pytest.raises(LLMUnavailable):
        OllamaClient().complete("sys", "user")


@pytest.mark.unit
def test_an_http_error_becomes_llm_unavailable(monkeypatch):
    monkeypatch.setattr(
        llm_module.requests,
        "post",
        lambda *a, **k: _StubResponse({}, 500, raise_for_status=requests.HTTPError("500")),
    )
    with pytest.raises(LLMUnavailable):
        OllamaClient().complete("sys", "user")


@pytest.mark.unit
def test_a_non_json_envelope_becomes_llm_unavailable(monkeypatch):
    monkeypatch.setattr(
        llm_module.requests,
        "post",
        lambda *a, **k: _StubResponse(ValueError("not json")),
    )
    with pytest.raises(LLMUnavailable, match="non-JSON envelope"):
        OllamaClient().complete("sys", "user")


@pytest.mark.unit
@pytest.mark.parametrize("content", ["", "   ", "\n"])
def test_an_empty_completion_becomes_llm_unavailable(monkeypatch, content):
    monkeypatch.setattr(
        llm_module.requests, "post", lambda *a, **k: _StubResponse(_chat_payload(content))
    )
    with pytest.raises(LLMUnavailable, match="empty completion"):
        OllamaClient().complete("sys", "user")


@pytest.mark.unit
def test_available_models_lists_tags(monkeypatch):
    monkeypatch.setattr(
        llm_module.requests,
        "get",
        lambda *a, **k: _StubResponse({"models": [{"name": "llama3.1:latest"}, {"name": "x:1"}]}),
    )
    assert OllamaClient().available_models() == ["llama3.1:latest", "x:1"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("configured", "available", "expected"),
    [
        ("llama3.1", ["llama3.1:latest"], True),
        ("llama3.1:latest", ["llama3.1:latest"], True),
        ("llama3.1", ["llama3.1:8b"], True),
        ("llama3.1", ["llama3.2:latest"], False),
        ("llama3.1", [], False),
    ],
)
def test_has_model_matches_with_or_without_the_tag(monkeypatch, configured, available, expected):
    """`llama3.1` and `llama3.1:latest` are the same model; a naive equality check
    would report the configured model as missing and fail the service check."""
    monkeypatch.setattr(
        llm_module.requests,
        "get",
        lambda *a, **k: _StubResponse({"models": [{"name": n} for n in available]}),
    )
    assert OllamaClient(model=configured).has_model() is expected


@pytest.mark.unit
def test_available_models_raises_when_ollama_is_down(monkeypatch):
    def fake_get(*args, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(llm_module.requests, "get", fake_get)

    with pytest.raises(LLMUnavailable, match="Cannot list models"):
        OllamaClient().available_models()
