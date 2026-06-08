"""Append PM-batch digest picks to the EP watchlist sheet in Stocks.xlsx."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from src.analysis.episodal_digest import (
    COL_GAP_CLOSE,
    COL_GAP_UP,
    COL_PIVOT,
    COL_REASON,
    COL_SYMBOL,
    _digest_sections,
    _enrich_sections_with_ai_reasons,
    _load_sheet_as_dicts,
    _pivot_is_true_or_blank,
    _to_float,
)

COL_LAST_OPEN = "last_open"
COL_LAST_CLOSE = "last_close"

# EP watchlist sheet columns (new rows from PM batch, starting 2026-05-22)
_COL_TICKER = 1
_COL_GAP_UP = 2
_COL_OPEN = 3
_COL_CLOSE = 4
_COL_DATE = 5
_COL_KIND = 6
_COL_GAP_CLOSE = 7
_COL_REASON = 8

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WATCHLIST_XLSX = _PROJECT_ROOT / "data" / "Stocks.xlsx"
DEFAULT_WATCHLIST_SHEET = "EP watchlist"

# Digest section indices after _digest_sections: [gap_up top10, gap_close top10, pivot all]
_IDX_TOP_GAP_CLOSE = 1
_IDX_PIVOT = 2


@dataclass(frozen=True)
class WatchlistRow:
    symbol: str
    report_date: date
    kind: str  # "EP" or "Surge"
    gap_up_pct: float | None
    open_price: float | None
    close_price: float | None
    gap_close_pct: float | None
    reason: str


def is_pm_episodal_slot() -> bool:
    marker = os.environ.get("EPISODAL_OK_MARKER_PATH", "").strip()
    return marker.endswith("_pm") or marker.endswith(".daily_episodal_last_ok_pm")


def watchlist_enabled() -> bool:
    v = os.environ.get("EP_WATCHLIST_ENABLED", "1").strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    return is_pm_episodal_slot()


def watchlist_xlsx_path() -> Path:
    raw = os.environ.get("EP_WATCHLIST_XLSX", "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_WATCHLIST_XLSX


def watchlist_sheet_name() -> str:
    return os.environ.get("EP_WATCHLIST_SHEET", DEFAULT_WATCHLIST_SHEET).strip() or DEFAULT_WATCHLIST_SHEET


def report_date_for_jobs() -> date:
    tz_name = os.environ.get("DAILY_JOBS_TZ", "America/New_York")
    return datetime.now(ZoneInfo(tz_name)).date()


def _reasons_from_sections(
    sections: list[tuple[str, list[str], list[list[Any]]]],
) -> dict[str, str]:
    out: dict[str, str] = {}
    for _title, hdrs, data in sections:
        if COL_REASON not in hdrs or COL_SYMBOL not in hdrs:
            continue
        ri = hdrs.index(COL_REASON)
        si = hdrs.index(COL_SYMBOL)
        for row in data:
            sym = str(row[si] if si < len(row) else "").strip().upper()
            if not sym:
                continue
            reason = str(row[ri] if ri < len(row) else "").strip()
            if reason:
                out[sym] = reason
    return out


def _symbols_in_section(
    sections: list[tuple[str, list[str], list[list[Any]]]], idx: int
) -> set[str]:
    if idx >= len(sections):
        return set()
    _title, hdrs, data = sections[idx]
    if COL_SYMBOL not in hdrs:
        return set()
    si = hdrs.index(COL_SYMBOL)
    out: set[str] = set()
    for row in data:
        sym = str(row[si] if si < len(row) else "").strip().upper()
        if sym:
            out.add(sym)
    return out


def _ordered_symbols_from_sections(
    sections: list[tuple[str, list[str], list[list[Any]]]],
) -> tuple[list[str], set[str], set[str]]:
    """Gap-close bucket (gap_up >= 15% or top 10 by gap_close), then pivot TRUE/blank."""
    top10_syms = _symbols_in_section(sections, _IDX_TOP_GAP_CLOSE)
    pivot_syms = _symbols_in_section(sections, _IDX_PIVOT)
    ordered: list[str] = []
    seen: set[str] = set()

    def add_from_section(idx: int) -> None:
        if idx >= len(sections):
            return
        _title, hdrs, data = sections[idx]
        if COL_SYMBOL not in hdrs:
            return
        si = hdrs.index(COL_SYMBOL)
        for row in data:
            sym = str(row[si] if si < len(row) else "").strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                ordered.append(sym)

    add_from_section(_IDX_TOP_GAP_CLOSE)
    add_from_section(_IDX_PIVOT)
    return ordered, top10_syms, pivot_syms


def _classify_kind(
    sym: str,
    row: dict[str, Any],
    *,
    top10_syms: set[str],
    pivot_syms: set[str],
) -> str:
    """EP if pivot pick (TRUE/blank), in pivot list, or in both top-10 and pivot lists; else Surge."""
    if sym in top10_syms and sym in pivot_syms:
        return "EP"
    if sym in pivot_syms or _pivot_is_true_or_blank(row.get(COL_PIVOT)):
        return "EP"
    return "Surge"


def build_pm_watchlist_rows(xlsx_path: Path, report_date: date | None = None) -> list[WatchlistRow]:
    """Build watchlist rows from the same digest sections as the PM email."""
    rd = report_date or report_date_for_jobs()
    rows = _load_sheet_as_dicts(xlsx_path)
    if not rows:
        return []

    by_sym: dict[str, dict[str, Any]] = {}
    for r in rows:
        sym = r.get(COL_SYMBOL)
        if sym is None:
            continue
        key = str(sym).strip().upper()
        if key:
            by_sym[key] = r

    sections, _pivot_count = _digest_sections(rows)
    sections = _enrich_sections_with_ai_reasons(sections)
    reasons = _reasons_from_sections(sections)
    symbols, top10_syms, pivot_syms = _ordered_symbols_from_sections(sections)

    out: list[WatchlistRow] = []
    for sym in symbols:
        r = by_sym.get(sym, {})
        kind = _classify_kind(sym, r, top10_syms=top10_syms, pivot_syms=pivot_syms)
        gap_up = _to_float(r.get(COL_GAP_UP))
        gap = _to_float(r.get(COL_GAP_CLOSE))
        open_px = _to_float(r.get(COL_LAST_OPEN))
        close_px = _to_float(r.get(COL_LAST_CLOSE))
        reason = reasons.get(sym, "").strip() or "(no AI blurb returned)"
        out.append(
            WatchlistRow(
                symbol=sym,
                report_date=rd,
                kind=kind,
                gap_up_pct=gap_up,
                open_price=open_px,
                close_price=close_px,
                gap_close_pct=gap,
                reason=reason,
            )
        )
    return out


def _cell_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _existing_symbol_dates(ws: Any, max_row: int) -> set[tuple[str, date]]:
    """Return (SYMBOL, date) pairs already on the sheet (column A + date column)."""
    existing: set[tuple[str, date]] = set()
    for row_idx in range(2, max_row + 1):
        sym = ws.cell(row_idx, _COL_TICKER).value
        if sym is None or not str(sym).strip():
            continue
        key = str(sym).strip().upper()
        d = _cell_date(ws.cell(row_idx, _COL_DATE).value)
        if d is None:
            # Legacy rows (date in column B before gap-up/open/close columns)
            d = _cell_date(ws.cell(row_idx, 2).value)
        if d is not None:
            existing.add((key, d))
    return existing


def _last_ticker_row(ws: Any) -> int:
    last = 1
    for row_idx in range(2, ws.max_row + 1):
        val = ws.cell(row_idx, 1).value
        if val is None:
            continue
        s = str(val).strip()
        if not s or s.lower().startswith("may "):
            continue
        last = row_idx
    return last


def append_pm_watchlist_rows(
    entries: list[WatchlistRow],
    *,
    xlsx_path: Path | None = None,
    sheet_name: str | None = None,
    skip_duplicates: bool = True,
) -> int:
    """
    Append rows to EP watchlist. Returns number of rows written.
    Columns: A=ticker, B=gap_up_pct, C=open (spike day), D=close (spike day),
    E=date, F=EP|Surge, G=gap_close_pct, H=reason.
    """
    if not entries:
        return 0

    path = xlsx_path or watchlist_xlsx_path()
    sheet = sheet_name or watchlist_sheet_name()
    if not path.is_file():
        raise FileNotFoundError(f"EP watchlist workbook not found: {path}")

    wb = load_workbook(path)
    try:
        if sheet not in wb.sheetnames:
            raise ValueError(f"Sheet {sheet!r} not in {path.name}; have: {wb.sheetnames}")
        ws = wb[sheet]
        start_row = _last_ticker_row(ws) + 1
        existing = _existing_symbol_dates(ws, start_row - 1) if skip_duplicates else set()

        written = 0
        row_idx = start_row
        for entry in entries:
            key = (entry.symbol, entry.report_date)
            if skip_duplicates and key in existing:
                logger.info("ep_watchlist: skip duplicate %s on %s", entry.symbol, entry.report_date)
                continue
            ws.cell(row_idx, _COL_TICKER, entry.symbol)
            if entry.gap_up_pct is not None:
                ws.cell(row_idx, _COL_GAP_UP, entry.gap_up_pct)
            if entry.open_price is not None:
                ws.cell(row_idx, _COL_OPEN, entry.open_price)
            if entry.close_price is not None:
                ws.cell(row_idx, _COL_CLOSE, entry.close_price)
            ws.cell(row_idx, _COL_DATE, entry.report_date)
            ws.cell(row_idx, _COL_KIND, entry.kind)
            if entry.gap_close_pct is not None:
                ws.cell(row_idx, _COL_GAP_CLOSE, entry.gap_close_pct)
            ws.cell(row_idx, _COL_REASON, entry.reason)
            existing.add(key)
            row_idx += 1
            written += 1

        if written:
            wb.save(path)
        return written
    finally:
        wb.close()


def dual_write_xlsx_enabled() -> bool:
    v = os.environ.get("EP_WATCHLIST_DUAL_WRITE_XLSX", "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def append_pm_watchlist_from_pivot(xlsx_path: Path, report_date: date | None = None) -> int:
    """Build rows from pivot; persist to warehouse and optionally append to Excel."""
    entries = build_pm_watchlist_rows(xlsx_path, report_date=report_date)
    n_db = 0
    try:
        from src.storage.db import warehouse_enabled
        from src.storage.repository import append_watchlist_events

        if warehouse_enabled() and entries:
            n_db = append_watchlist_events(entries, source_slot="pm")
            logger.info("ep_watchlist: warehouse wrote %s row(s)", n_db)
    except Exception as exc:
        logger.warning("ep_watchlist: warehouse append failed: %s", exc)

    n_xlsx = 0
    if dual_write_xlsx_enabled() and entries:
        n_xlsx = append_pm_watchlist_rows(entries)
        logger.info("ep_watchlist: xlsx appended %s row(s) to %s", n_xlsx, watchlist_xlsx_path())

    return n_db if n_db else n_xlsx
