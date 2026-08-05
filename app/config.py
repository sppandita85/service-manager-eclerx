"""Typed application settings, loaded once from .env.

Every credential, database name, port, model name and tuning knob in the app comes
from here. Nothing downstream reads os.environ directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    # Postgres
    database_url: str
    admin_database_url: str
    postgres_container: str

    # Ollama
    ollama_host: str
    ollama_model: str
    ollama_timeout_s: float

    # Agent tuning
    match_threshold: float
    search_top_n: int
    search_weight_fts: float
    search_weight_keyword: float
    search_weight_trgm: float
    search_trgm_min: float

    # Streamlit
    streamlit_port: int
    streamlit_health_path: str

    @property
    def database_name(self) -> str:
        """The bare database name, parsed off the end of database_url.

        The migration runner needs this separately from the URL, because
        CREATE DATABASE must be issued against a *different* database
        (admin_database_url).
        """
        return self.database_url.rsplit("/", 1)[-1].split("?")[0]

    @property
    def health_url(self) -> str:
        """Full URL of the Streamlit health endpoint, used by deploy and smoke tests."""
        return f"http://localhost:{self.streamlit_port}{self.streamlit_health_path}"


def _get(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_settings() -> Settings:
    return Settings(
        database_url=_get(
            "DATABASE_URL",
            "postgresql://postgres:postgres@localhost:5432/service_manager_eclerx",
        ),
        admin_database_url=_get(
            "ADMIN_DATABASE_URL",
            "postgresql://postgres:postgres@localhost:5432/postgres",
        ),
        postgres_container=_get("POSTGRES_CONTAINER", "postgres"),
        ollama_host=_get("OLLAMA_HOST", "http://localhost:11434"),
        ollama_model=_get("OLLAMA_MODEL", "llama3.1"),
        ollama_timeout_s=float(_get("OLLAMA_TIMEOUT_S", "90")),
        match_threshold=float(_get("MATCH_THRESHOLD", "0.10")),
        search_top_n=int(_get("SEARCH_TOP_N", "3")),
        search_weight_fts=float(_get("SEARCH_WEIGHT_FTS", "0.5")),
        search_weight_keyword=float(_get("SEARCH_WEIGHT_KEYWORD", "0.3")),
        search_weight_trgm=float(_get("SEARCH_WEIGHT_TRGM", "0.2")),
        search_trgm_min=float(_get("SEARCH_TRGM_MIN", "0.5")),
        streamlit_port=int(_get("STREAMLIT_PORT", "8501")),
        streamlit_health_path=_get("STREAMLIT_HEALTH_PATH", "/_stcore/health"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached accessor. Tests that need a different DATABASE_URL patch the env and
    call get_settings.cache_clear() rather than reaching into a module global."""
    return load_settings()


settings = get_settings()
