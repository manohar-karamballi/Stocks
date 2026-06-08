#!/usr/bin/env python3
"""Import EP watchlist and manual notes from data/Stocks.xlsx into DuckDB."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openpyxl import load_workbook

from src.storage.db import init_db, warehouse_enabled
from src.analysis.ep_watchlist import WatchlistRow
from src.storage.repository import (
    _parse_trade_date,
    _to_float,
    append_watchlist_events,
    get_connection,
    upsert_symbol,
    upsert_user_note,
)

load_dotenv(ROOT / ".env")

DEFAULT_XLSX = ROOT / "data" / "Stocks.xlsx"
DEFAULT_SHEET = "EP watchlist"
_MONTH_HDR = re.compile(r"^may\s+\d", re.I)


def _cell_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return _parse_trade_date(value)


def _is_ticker(val) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    if not s or _MONTH_HDR.match(s):
        return False
    if len(s) > 12:
        return False
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9.\-]{0,9}$", s))


def _row_is_new_layout(b_val, c_val, e_val) -> bool:
    """New layout: B/C are numeric prices, E is date."""
    if _cell_date(e_val) is not None:
        return _to_float(b_val) is not None or _to_float(c_val) is not None
    return False


def _parse_row(ws, row_idx: int) -> dict | None:
    a = ws.cell(row_idx, 1).value
    if not _is_ticker(a):
        return None
    sym = str(a).strip().upper()
    b = ws.cell(row_idx, 2).value
    c = ws.cell(row_idx, 3).value
    d = ws.cell(row_idx, 4).value
    e = ws.cell(row_idx, 5).value
    f = ws.cell(row_idx, 6).value
    g = ws.cell(row_idx, 7).value
    h = ws.cell(row_idx, 8).value

    if _row_is_new_layout(b, c, e):
        return {
            "symbol": sym,
            "event_date": _cell_date(e),
            "kind": str(f or "").strip() or "Surge",
            "gap_up_pct": _to_float(b),
            "open_price": _to_float(c),
            "close_price": _to_float(d),
            "gap_close_pct": _to_float(g),
            "reason": str(h or "").strip(),
            "catalyst": None,
            "pullback": None,
            "rating": None,
            "shape": None,
            "layout": "new",
        }

    # Legacy: B=date, C=kind, D=gap_close, E=reason; F–H may be manual fields
    event_date = _cell_date(b)
    if event_date is None:
        return None
    return {
        "symbol": sym,
        "event_date": event_date,
        "kind": str(c or "").strip() or "Surge",
        "gap_up_pct": None,
        "open_price": None,
        "close_price": None,
        "gap_close_pct": _to_float(d),
        "reason": str(e or "").strip(),
        "catalyst": str(f or "").strip() or None,
        "pullback": str(g or "").strip() if g is not None else None,
        "rating": str(h or "").strip() if h is not None else None,
        "shape": None,
        "layout": "legacy",
    }


def import_workbook(
    xlsx_path: Path,
    sheet_name: str,
    *,
    dry_run: bool = False,
) -> dict[str, int]:
    if not warehouse_enabled():
        print("WAREHOUSE_ENABLED=0; nothing imported.")
        return {"watchlist": 0, "notes": 0}

    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)

    if not dry_run:
        init_db()

    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"Sheet {sheet_name!r} not in {xlsx_path.name}")
        ws = wb[sheet_name]
        rows_parsed: list[dict] = []
        for row_idx in range(2, ws.max_row + 1):
            parsed = _parse_row(ws, row_idx)
            if parsed:
                rows_parsed.append(parsed)
    finally:
        wb.close()

    counts = {"watchlist": 0, "notes": 0, "skipped": 0}
    if dry_run:
        print(f"Dry run: would import {len(rows_parsed)} watchlist row(s)")
        return counts

    watchlist_entries = []
    con = get_connection()
    try:
        for p in rows_parsed:
            sym = p["symbol"]
            ed = p["event_date"]
            if ed is None:
                counts["skipped"] += 1
                continue
            upsert_symbol(con, symbol=sym)
            watchlist_entries.append(
                WatchlistRow(
                    symbol=sym,
                    report_date=ed,
                    kind=p["kind"],
                    gap_up_pct=p["gap_up_pct"],
                    open_price=p["open_price"],
                    close_price=p["close_price"],
                    gap_close_pct=p["gap_close_pct"],
                    reason=p["reason"] or "(imported from xlsx)",
                )
            )
            if p.get("catalyst") or p.get("pullback") or p.get("rating") or p.get("shape"):
                upsert_user_note(
                    con,
                    symbol=sym,
                    note_date=ed,
                    catalyst=p.get("catalyst"),
                    pullback=p.get("pullback"),
                    rating=str(p.get("rating")) if p.get("rating") is not None else None,
                    shape=p.get("shape"),
                )
                counts["notes"] += 1
    finally:
        con.close()

    counts["watchlist"] = append_watchlist_events(watchlist_entries, source_slot="import")
    print(
        f"Imported {counts['watchlist']} watchlist event(s), "
        f"{counts['notes']} user note(s), skipped {counts['skipped']}."
    )
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Import Stocks.xlsx EP watchlist into DuckDB")
    parser.add_argument("--file", type=Path, default=DEFAULT_XLSX)
    parser.add_argument("--sheet", default=DEFAULT_SHEET)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    import_workbook(args.file, args.sheet, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
