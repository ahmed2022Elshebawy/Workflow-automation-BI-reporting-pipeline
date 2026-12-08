"""Shared test configuration.

* Unit tests run anywhere.
* DB/API tests need TEST_DATABASE_URL (asyncpg URL to a DISPOSABLE database); they are skipped
  otherwise. The schema is rebuilt with Alembic and seeded.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TEST_DB = os.getenv("TEST_DATABASE_URL")
BACKEND = Path(__file__).resolve().parents[1]

# Configure the app BEFORE anything imports app.config / app.main.
if TEST_DB:
    os.environ["DATABASE_URL"] = TEST_DB
os.environ.setdefault("SCHEDULER_ENABLED", "false")
os.environ["LLM_PROVIDER"] = "mock"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["API_KEY"] = ""
os.environ.setdefault("LOG_LEVEL", "WARNING")

requires_db = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")
# The app engine is a process-wide singleton, so every async test shares one session-scoped loop.
session_loop = pytest.mark.asyncio(loop_scope="session")


def reset_database() -> None:
    """Drop and rebuild the schema via Alembic, then seed demo data."""
    env = {**os.environ, "DATABASE_URL": TEST_DB or ""}
    for args in (["-m", "alembic", "downgrade", "base"], ["-m", "alembic", "upgrade", "head"]):
        subprocess.run([sys.executable, *args], cwd=BACKEND, env=env, check=True, capture_output=True)
