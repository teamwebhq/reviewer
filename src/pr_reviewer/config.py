"""Deployment configuration, read from the environment."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", env_file=".env", extra="ignore")

    database_path: Path = Path("data/reviewer.db")

    # One active plugin per kind: an entry-point name, or `exec:<command line>` for an
    # out-of-process plugin speaking the JSON-RPC protocol.
    forge: str = "fake"
    sandbox: str = "fake"
    agent: str = "fake"
    store: str = "memory"

    secret_key: str = "dev-only-secret-key"
    encryption_key: str = "dev-only-encryption-key"

    worker_concurrency: int = 4
    start_worker: bool = True

    def plugin_options(self, kind: str) -> dict[str, str]:
        """Options for the active plugin of a kind, from env vars named
        `PLUGIN_<KIND>_<OPTION>` (e.g. PLUGIN_SANDBOX_TOKEN)."""
        import os

        prefix = f"PLUGIN_{kind.upper()}_"
        return {k[len(prefix) :].lower(): v for k, v in os.environ.items() if k.startswith(prefix)}
