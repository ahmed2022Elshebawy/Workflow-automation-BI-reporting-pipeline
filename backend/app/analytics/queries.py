"""Load and execute the analytics .sql files with bound parameters.

All KPI arithmetic (counts, averages, rates, WoW deltas) happens inside these SQL files.
Python only converts PostgreSQL types into JSON-friendly values — it never recomputes a metric.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SQL_DIR = Path(__file__).parent / "sql"
JSON_COLUMNS = {"top_branches", "sample_summaries", "sample_summaries_localized"}

QUERY_NAMES = (
    "kpi_window",
    "breakdown_category",
    "breakdown_priority",
    "top_issue_tags",
    "branch_hotspots",
    "sla_risk",
    "status_snapshot",
)


@lru_cache
def load_sql(name: str) -> str:
    if name not in QUERY_NAMES:
        raise KeyError(f"Unknown analytics query {name!r}")
    return (SQL_DIR / f"{name}.sql").read_text(encoding="utf-8")


def _convert(column: str, value: Any) -> Any:
    if isinstance(value, Decimal):
        # 46 stays an int; 18.0 / 35.3 stay floats exactly as rounded by SQL.
        return (
            int(value)
            if value == value.to_integral_value() and value.as_tuple().exponent >= 0
            else float(value)
        )
    if column in JSON_COLUMNS and isinstance(value, str):
        return json.loads(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


async def run_query(session: AsyncSession, name: str, **params: Any) -> list[dict[str, Any]]:
    result = await session.execute(text(load_sql(name)), params)
    cols = list(result.keys())
    return [{c: _convert(c, v) for c, v in zip(cols, row, strict=True)} for row in result.all()]
