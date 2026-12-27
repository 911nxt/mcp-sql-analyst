"""Pydantic configuration settings for mcp-sql-analyst."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or an optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str = Field(
        default="sqlite:///data/demo_saas.db",
        description="SQLite (`sqlite:///path/to/db`) or PostgreSQL (`postgresql://...`) URL.",
    )
    default_row_limit: int = Field(
        default=100,
        ge=1,
        le=100_000,
        description="Row limit injected automatically when a SELECT omits LIMIT.",
    )
    max_row_limit: int = Field(
        default=1000,
        ge=1,
        le=100_000,
        description="Hard upper bound enforced on any query's LIMIT clause.",
    )
    query_timeout_seconds: int = Field(
        default=10,
        ge=1,
        le=300,
        description="Maximum execution time in seconds for any single query.",
    )

    @model_validator(mode="after")
    def _validate_limits(self) -> Settings:
        if self.default_row_limit > self.max_row_limit:
            raise ValueError(
                f"DEFAULT_ROW_LIMIT ({self.default_row_limit}) cannot exceed "
                f"MAX_ROW_LIMIT ({self.max_row_limit})."
            )
        return self

    @property
    def dialect(self) -> Literal["sqlite", "postgres"]:
        """Infer the sqlglot dialect from DATABASE_URL."""
        url = self.database_url.strip().lower()
        if url.startswith(("sqlite:///", "sqlite://")):
            return "sqlite"
        if url.startswith(("postgresql://", "postgres://")):
            return "postgres"
        raise ValueError(
            f"Unsupported DATABASE_URL scheme in {self.database_url!r}. "
            "Expected 'sqlite:///...' or 'postgresql://...'."
        )

    @property
    def sqlite_path(self) -> Path:
        """Extract and resolve the filesystem path from a SQLite DATABASE_URL."""
        if self.dialect != "sqlite":
            raise ValueError("sqlite_path is only available for SQLite DATABASE_URL values.")
        raw = self.database_url.strip()
        if raw.startswith(("sqlite:////", "sqlite:///")):
            path_str = raw[len("sqlite:///") :]
        elif raw.startswith("sqlite://"):
            path_str = raw[len("sqlite://") :]
        else:
            raise ValueError(f"Invalid SQLite URL: {self.database_url!r}")
        return Path(path_str).expanduser().resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings()
