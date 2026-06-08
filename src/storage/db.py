"""DuckDB connection and schema initialization."""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

from src.config_loader import PROJECT_ROOT

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
_DEFAULT_WAREHOUSE = PROJECT_ROOT / "data" / "warehouse" / "stocks.duckdb"


def get_warehouse_path() -> Path:
    raw = os.environ.get("WAREHOUSE_PATH", "").strip()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        return p
    return _DEFAULT_WAREHOUSE


def warehouse_enabled() -> bool:
    v = os.environ.get("WAREHOUSE_ENABLED", "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def init_db(path: Path | None = None) -> Path:
    """Create warehouse directory and apply schema. Returns DB path."""
    db_path = path or get_warehouse_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        con.execute(sql)
    finally:
        con.close()
    return db_path


def get_connection(path: Path | None = None) -> duckdb.DuckDBPyConnection:
    db_path = path or get_warehouse_path()
    if not db_path.parent.exists():
        db_path.parent.mkdir(parents=True, exist_ok=True)
    if not db_path.is_file():
        init_db(db_path)
    return duckdb.connect(str(db_path))
