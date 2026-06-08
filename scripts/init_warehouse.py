#!/usr/bin/env python3
"""Initialize DuckDB warehouse schema."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from src.storage.db import get_warehouse_path, init_db

load_dotenv(ROOT / ".env")


def main() -> int:
    path = init_db()
    print(f"Warehouse ready: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
