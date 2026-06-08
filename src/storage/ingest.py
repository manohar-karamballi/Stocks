"""Ingest episodal pivot workbook into DuckDB."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from src.analysis.episodal_digest import _load_sheet_as_dicts
from src.storage.db import get_connection, get_warehouse_path, init_db, warehouse_enabled
from src.storage.repository import (
    _parse_trade_date,
    record_ingest_run,
    upsert_bar,
    upsert_snapshot,
    upsert_symbol,
)

logger = logging.getLogger(__name__)

_BAR_SOURCE = "episodal_pivot"


def episodal_slot_from_env() -> str:
    marker = os.environ.get("EPISODAL_OK_MARKER_PATH", "").strip()
    for suffix in ("_pm", "_mid", "_early", "_am"):
        if marker.endswith(suffix) or marker.endswith(f".daily_episodal_last_ok{suffix}"):
            return suffix.lstrip("_")
    return "manual"


def _run_id_from_path(pivot_path: Path) -> str:
    stem = pivot_path.stem
    if stem.startswith("episodal_pivot_"):
        return stem
    return f"episodal_pivot_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def _volume_int(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def ingest_pivot_workbook(
    pivot_path: Path,
    *,
    source_slot: str | None = None,
    run_id: str | None = None,
) -> dict[str, int]:
    """
    Load pivot xlsx rows into symbols, bars_daily, ticker_snapshots.
    Returns counts dict.
    """
    if not warehouse_enabled():
        return {"symbols": 0, "snapshots": 0, "bars": 0}

    pivot_path = Path(pivot_path)
    if not pivot_path.is_file():
        raise FileNotFoundError(pivot_path)

    slot = source_slot or episodal_slot_from_env()
    rid = run_id or _run_id_from_path(pivot_path)
    started = datetime.now()

    db_path = get_warehouse_path()
    if not db_path.is_file():
        init_db(db_path)

    rows = _load_sheet_as_dicts(pivot_path)
    counts = {"symbols": 0, "snapshots": 0, "bars": 0}

    con = get_connection(db_path)
    try:
        record_ingest_run(
            con,
            run_id=rid,
            source_slot=slot,
            pivot_path=str(pivot_path),
            status="running",
            started_at=started,
        )
        for row in rows:
            sym = str(row.get("symbol", "")).strip().upper()
            if not sym or sym == "SYMBOL":
                continue

            trade_date = _parse_trade_date(row.get("anchor_trade_date"))
            if trade_date is None:
                trade_date = _parse_trade_date(row.get("last_date"))
            if trade_date is None:
                trade_date = _parse_trade_date(row.get("report_date_requested"))
            if trade_date is None:
                continue

            upsert_symbol(
                con,
                symbol=sym,
                yahoo_symbol=str(row.get("yahoo_symbol", "") or "") or None,
                company_name=str(row.get("company_name", "") or "") or None,
            )
            counts["symbols"] += 1

            upsert_snapshot(
                con,
                symbol=sym,
                trade_date=trade_date,
                run_id=rid,
                source_slot=slot,
                row=row,
            )
            counts["snapshots"] += 1

            open_px = row.get("last_open")
            close_px = row.get("last_close")
            try:
                o = float(open_px) if open_px not in (None, "") else None
                c = float(close_px) if close_px not in (None, "") else None
            except (TypeError, ValueError):
                o, c = None, None
            if o is not None and c is not None:
                hi = max(o, c)
                lo = min(o, c)
                vol = _volume_int(row.get("volume_latest"))
                upsert_bar(
                    con,
                    symbol=sym,
                    trade_date=trade_date,
                    source=_BAR_SOURCE,
                    open_px=o,
                    high=hi,
                    low=lo,
                    close_px=c,
                    volume=vol,
                )
                counts["bars"] += 1

        record_ingest_run(
            con,
            run_id=rid,
            source_slot=slot,
            pivot_path=str(pivot_path),
            status="ok",
            started_at=started,
            finished_at=datetime.now(),
            symbols_count=counts["symbols"],
            snapshots_count=counts["snapshots"],
            bars_count=counts["bars"],
        )
    except Exception as exc:
        record_ingest_run(
            con,
            run_id=rid,
            source_slot=slot,
            pivot_path=str(pivot_path),
            status="failed",
            started_at=started,
            finished_at=datetime.now(),
            error_message=str(exc),
        )
        raise
    finally:
        con.close()

    logger.info(
        "warehouse ingest %s: %s symbols, %s snapshots, %s bars",
        rid,
        counts["symbols"],
        counts["snapshots"],
        counts["bars"],
    )
    return counts
