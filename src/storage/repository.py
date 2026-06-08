"""CRUD and query helpers for the DuckDB warehouse."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any

from src.storage.db import get_connection

logger = logging.getLogger(__name__)

_PROMOTED_SNAPSHOT_KEYS = frozenset(
    {
        "symbol",
        "company_name",
        "yahoo_symbol",
        "anchor_trade_date",
        "gap_up_pct",
        "gap_close_pct",
        "last_open",
        "last_close",
        "volume_vs_ma20_ratio",
        "Potential Episodal Pivot",
    }
)


def _parse_trade_date(val: Any) -> date | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10]
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().replace(",", ""))
    except ValueError:
        return None


def _to_bool(v: Any) -> bool | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return None


def upsert_symbol(
    con: Any,
    *,
    symbol: str,
    yahoo_symbol: str | None = None,
    company_name: str | None = None,
) -> None:
    sym = symbol.strip().upper()
    if not sym:
        return
    con.execute(
        """
        INSERT INTO symbols (symbol, yahoo_symbol, company_name, active, updated_at)
        VALUES (?, ?, ?, TRUE, now())
        ON CONFLICT (symbol) DO UPDATE SET
            yahoo_symbol = COALESCE(excluded.yahoo_symbol, symbols.yahoo_symbol),
            company_name = COALESCE(excluded.company_name, symbols.company_name),
            updated_at = now()
        """,
        [sym, yahoo_symbol, company_name],
    )


def upsert_bar(
    con: Any,
    *,
    symbol: str,
    trade_date: date,
    source: str,
    open_px: float | None,
    high: float | None,
    low: float | None,
    close_px: float | None,
    volume: int | None,
) -> None:
    sym = symbol.strip().upper()
    con.execute(
        """
        INSERT INTO bars_daily (symbol, trade_date, source, open, high, low, close, volume)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (symbol, trade_date, source) DO UPDATE SET
            open = excluded.open,
            high = excluded.high,
            low = excluded.low,
            close = excluded.close,
            volume = excluded.volume
        """,
        [sym, trade_date, source, open_px, high, low, close_px, volume],
    )


def upsert_snapshot(
    con: Any,
    *,
    symbol: str,
    trade_date: date,
    run_id: str,
    source_slot: str | None,
    row: dict[str, Any],
) -> None:
    sym = symbol.strip().upper()
    promoted = {k: row.get(k) for k in _PROMOTED_SNAPSHOT_KEYS if k in row}
    rest = {k: v for k, v in row.items() if k not in _PROMOTED_SNAPSHOT_KEYS}
    metrics_json = json.dumps(rest, default=str)

    pivot = _to_bool(row.get("Potential Episodal Pivot"))
    con.execute(
        """
        INSERT INTO ticker_snapshots (
            symbol, trade_date, run_id, source_slot, company_name,
            gap_up_pct, gap_close_pct, last_open, last_close,
            potential_episodal_pivot, volume_vs_ma20_ratio, metrics_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (symbol, trade_date, run_id) DO UPDATE SET
            source_slot = excluded.source_slot,
            company_name = excluded.company_name,
            gap_up_pct = excluded.gap_up_pct,
            gap_close_pct = excluded.gap_close_pct,
            last_open = excluded.last_open,
            last_close = excluded.last_close,
            potential_episodal_pivot = excluded.potential_episodal_pivot,
            volume_vs_ma20_ratio = excluded.volume_vs_ma20_ratio,
            metrics_json = excluded.metrics_json,
            captured_at = now()
        """,
        [
            sym,
            trade_date,
            run_id,
            source_slot,
            row.get("company_name"),
            _to_float(row.get("gap_up_pct")),
            _to_float(row.get("gap_close_pct")),
            _to_float(row.get("last_open")),
            _to_float(row.get("last_close")),
            pivot,
            _to_float(row.get("volume_vs_ma20_ratio")),
            metrics_json,
        ],
    )


def append_watchlist_events(
    entries: list[Any],
    *,
    source_slot: str = "pm",
    path: Any = None,
) -> int:
    """Append watchlist rows (WatchlistRow dataclass or dict). Returns rows written."""
    from src.storage.db import get_warehouse_path, warehouse_enabled

    if not warehouse_enabled() or not entries:
        return 0

    con = get_connection(path or get_warehouse_path())
    written = 0
    try:
        for entry in entries:
            if hasattr(entry, "symbol"):
                sym = entry.symbol
                event_date = entry.report_date
                kind = entry.kind
                gap_up = entry.gap_up_pct
                open_px = entry.open_price
                close_px = entry.close_price
                gap_close = entry.gap_close_pct
                reason = entry.reason
            else:
                sym = entry["symbol"]
                event_date = entry["report_date"]
                kind = entry.get("kind", "Surge")
                gap_up = entry.get("gap_up_pct")
                open_px = entry.get("open_price")
                close_px = entry.get("close_price")
                gap_close = entry.get("gap_close_pct")
                reason = entry.get("reason", "")

            key_sym = str(sym).strip().upper()
            if not key_sym or event_date is None:
                continue
            try:
                con.execute(
                    """
                    INSERT INTO watchlist_events (
                        symbol, event_date, source_slot, kind,
                        gap_up_pct, open_price, close_price, gap_close_pct, reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (symbol, event_date, source_slot) DO UPDATE SET
                        kind = excluded.kind,
                        gap_up_pct = excluded.gap_up_pct,
                        open_price = excluded.open_price,
                        close_price = excluded.close_price,
                        gap_close_pct = excluded.gap_close_pct,
                        reason = excluded.reason
                    """,
                    [
                        key_sym,
                        event_date,
                        source_slot,
                        kind,
                        gap_up,
                        open_px,
                        close_px,
                        gap_close,
                        reason or "",
                    ],
                )
                written += 1
            except Exception as exc:
                logger.warning("watchlist_events skip %s: %s", key_sym, exc)
        return written
    finally:
        con.close()


def upsert_user_note(
    con: Any,
    *,
    symbol: str,
    note_date: date | None,
    catalyst: str | None = None,
    pullback: str | None = None,
    rating: str | None = None,
    shape: str | None = None,
    notes: str | None = None,
) -> None:
    sym = symbol.strip().upper()
    nd = note_date or date.today()
    con.execute(
        """
        INSERT INTO user_notes (symbol, note_date, catalyst, pullback, rating, shape, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, now())
        ON CONFLICT (symbol, note_date) DO UPDATE SET
            catalyst = COALESCE(excluded.catalyst, user_notes.catalyst),
            pullback = COALESCE(excluded.pullback, user_notes.pullback),
            rating = COALESCE(excluded.rating, user_notes.rating),
            shape = COALESCE(excluded.shape, user_notes.shape),
            notes = COALESCE(excluded.notes, user_notes.notes),
            updated_at = now()
        """,
        [sym, nd, catalyst, pullback, rating, shape, notes],
    )


def record_ingest_run(
    con: Any,
    *,
    run_id: str,
    source_slot: str | None,
    pivot_path: str | None,
    status: str,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    symbols_count: int = 0,
    snapshots_count: int = 0,
    bars_count: int = 0,
    watchlist_count: int = 0,
    error_message: str | None = None,
) -> None:
    con.execute(
        """
        INSERT INTO ingest_runs (
            run_id, source_slot, pivot_path, started_at, finished_at, status,
            symbols_count, snapshots_count, bars_count, watchlist_count, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (run_id) DO UPDATE SET
            source_slot = excluded.source_slot,
            pivot_path = excluded.pivot_path,
            started_at = COALESCE(excluded.started_at, ingest_runs.started_at),
            finished_at = excluded.finished_at,
            status = excluded.status,
            symbols_count = excluded.symbols_count,
            snapshots_count = excluded.snapshots_count,
            bars_count = excluded.bars_count,
            watchlist_count = excluded.watchlist_count,
            error_message = excluded.error_message
        """,
        [
            run_id,
            source_slot,
            pivot_path,
            started_at,
            finished_at,
            status,
            symbols_count,
            snapshots_count,
            bars_count,
            watchlist_count,
            error_message,
        ],
    )


# --- Query helpers for Streamlit ---


def query_watchlist_events(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    kind: str | None = None,
    min_gap_up: float | None = None,
    min_gap_close: float | None = None,
    reason_contains: str | None = None,
    symbol: str | None = None,
) -> list[dict[str, Any]]:
    con = get_connection()
    try:
        clauses = ["1=1"]
        params: list[Any] = []
        if date_from:
            clauses.append("event_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("event_date <= ?")
            params.append(date_to)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if min_gap_up is not None:
            clauses.append("gap_up_pct >= ?")
            params.append(min_gap_up)
        if min_gap_close is not None:
            clauses.append("gap_close_pct >= ?")
            params.append(min_gap_close)
        if reason_contains:
            clauses.append("LOWER(reason) LIKE ?")
            params.append(f"%{reason_contains.lower()}%")
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.strip().upper())
        sql = f"""
            SELECT symbol, event_date, source_slot, kind, gap_up_pct, open_price,
                   close_price, gap_close_pct, reason, created_at
            FROM watchlist_events
            WHERE {' AND '.join(clauses)}
            ORDER BY event_date DESC, symbol
        """
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def query_latest_snapshots(
    *,
    pivot_only: bool | None = None,
    min_volume_ratio: float | None = None,
    symbol: str | None = None,
) -> list[dict[str, Any]]:
    con = get_connection()
    try:
        clauses = ["1=1"]
        params: list[Any] = []
        if pivot_only is True:
            clauses.append("potential_episodal_pivot = TRUE")
        elif pivot_only is False:
            clauses.append("(potential_episodal_pivot = FALSE OR potential_episodal_pivot IS NULL)")
        if min_volume_ratio is not None:
            clauses.append("volume_vs_ma20_ratio >= ?")
            params.append(min_volume_ratio)
        if symbol:
            clauses.append("s.symbol = ?")
            params.append(symbol.strip().upper())
        sql = f"""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY symbol ORDER BY trade_date DESC, captured_at DESC
                ) AS rn
                FROM ticker_snapshots
            )
            SELECT symbol, trade_date, run_id, source_slot, company_name,
                   gap_up_pct, gap_close_pct, last_open, last_close,
                   potential_episodal_pivot, volume_vs_ma20_ratio
            FROM ranked s
            WHERE rn = 1 AND {' AND '.join(clauses)}
            ORDER BY gap_close_pct DESC NULLS LAST
        """
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def query_bars_daily(
    symbol: str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    source: str | None = None,
) -> list[dict[str, Any]]:
    con = get_connection()
    try:
        clauses = ["symbol = ?"]
        params: list[Any] = [symbol.strip().upper()]
        if date_from:
            clauses.append("trade_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("trade_date <= ?")
            params.append(date_to)
        if source:
            clauses.append("source = ?")
            params.append(source)
        sql = f"""
            SELECT symbol, trade_date, source, open, high, low, close, volume
            FROM bars_daily
            WHERE {' AND '.join(clauses)}
            ORDER BY trade_date
        """
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def query_watchlist_markers(symbol: str) -> list[dict[str, Any]]:
    con = get_connection()
    try:
        cur = con.execute(
            """
            SELECT event_date, kind, gap_up_pct, gap_close_pct
            FROM watchlist_events
            WHERE symbol = ?
            ORDER BY event_date
            """,
            [symbol.strip().upper()],
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def query_user_notes(symbol: str | None = None) -> list[dict[str, Any]]:
    con = get_connection()
    try:
        if symbol:
            cur = con.execute(
                """
                SELECT symbol, note_date, catalyst, pullback, rating, shape, notes, updated_at
                FROM user_notes WHERE symbol = ?
                ORDER BY note_date DESC NULLS LAST
                """,
                [symbol.strip().upper()],
            )
        else:
            cur = con.execute(
                """
                SELECT symbol, note_date, catalyst, pullback, rating, shape, notes, updated_at
                FROM user_notes
                ORDER BY symbol, note_date DESC NULLS LAST
                """
            )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def list_tracked_symbols() -> list[str]:
    con = get_connection()
    try:
        cur = con.execute(
            """
            SELECT DISTINCT symbol FROM (
                SELECT symbol FROM symbols WHERE active
                UNION SELECT symbol FROM watchlist_events
                UNION SELECT symbol FROM bars_daily
            ) ORDER BY symbol
            """
        )
        return [row[0] for row in cur.fetchall()]
    finally:
        con.close()
