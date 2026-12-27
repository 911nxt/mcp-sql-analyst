"""Shared pytest fixtures generating a fresh deterministic demo database."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from mcp_sql_analyst.config import Settings
from mcp_sql_analyst.db import SQLiteAdapter

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_seeder_module() -> ModuleType:
    seeder_path = REPO_ROOT / "scripts" / "seed_demo_db.py"
    spec = importlib.util.spec_from_file_location("seed_demo_db", seeder_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load seeder module from {seeder_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def demo_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a fresh deterministic demo SaaS SQLite database for the test session."""
    db_path = tmp_path_factory.mktemp("data") / "demo_saas.db"
    seeder = _load_seeder_module()
    counts = seeder.seed_database(db_path=db_path, seed=42)
    assert sum(counts.values()) >= 100
    return db_path


@pytest.fixture()
def sqlite_adapter(demo_db_path: Path) -> SQLiteAdapter:
    """Return a SQLiteAdapter bound to the temporary demo database."""
    return SQLiteAdapter(
        db_path=demo_db_path,
        default_row_limit=100,
        max_row_limit=1000,
        query_timeout_seconds=10,
    )


@pytest.fixture()
def test_settings(demo_db_path: Path) -> Settings:
    """Return Settings pointing at the temporary demo database."""
    return Settings(
        database_url=f"sqlite:///{demo_db_path.as_posix()}",
        default_row_limit=100,
        max_row_limit=1000,
        query_timeout_seconds=10,
    )
