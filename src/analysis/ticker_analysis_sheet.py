"""Read/write the Ticker_Analysis sheet in Stocks.xlsx (openpyxl)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

from src.config_loader import PROJECT_ROOT, load_yaml

# Canonical column names (header row may use minor variants)
COL_TICKER = "Stock ticker"
COL_STATUS = "Status"
COL_VCP = "VCP?"
COL_VCP_REASON = "VCP reasoning"
COL_EP = "EP?"
COL_EP_REASON = "EP reasoning"
COL_VOL_CONTRACTED = "Volume contracted"
COL_PRICE_PCT = "Price % change"
COL_SPIKE_DATE = "Recent spike date"
COL_SPIKE_PCT = "Recent spike %"
COL_SPIKE_OPEN = "Recent spike open price"
COL_SPIKE_CLOSE = "Recent spike's closing price"
COL_CURRENT_PRICE = "Current market price"
COL_PRICE_STABILIZED = "Price stabilized?"
COL_ENTRY_SETUP = "Entry setup?"

DEFAULT_HEADERS: list[str] = [
    COL_TICKER,
    COL_STATUS,
    COL_VCP,
    COL_VCP_REASON,
    COL_EP,
    COL_EP_REASON,
    COL_VOL_CONTRACTED,
    COL_PRICE_PCT,
    COL_SPIKE_DATE,
    COL_SPIKE_PCT,
    COL_SPIKE_OPEN,
    COL_SPIKE_CLOSE,
    COL_CURRENT_PRICE,
    COL_PRICE_STABILIZED,
    COL_ENTRY_SETUP,
]

_HEADER_ALIASES: dict[str, str] = {
    "stock ticker": COL_TICKER,
    "ticker": COL_TICKER,
    "symbol": COL_TICKER,
    "status": COL_STATUS,
    "vcp": COL_VCP,
    "vcp?": COL_VCP,
    "vcp reasoning": COL_VCP_REASON,
    "ep": COL_EP,
    "ep?": COL_EP,
    "ep reasoning": COL_EP_REASON,
    "volume contracted": COL_VOL_CONTRACTED,
    "price % change": COL_PRICE_PCT,
    "price pct change": COL_PRICE_PCT,
    "recent spike date": COL_SPIKE_DATE,
    "recent spike %": COL_SPIKE_PCT,
    "recent spike percent": COL_SPIKE_PCT,
    "recent spike open": COL_SPIKE_OPEN,
    "recent spike open price": COL_SPIKE_OPEN,
    "recent spike closing price": COL_SPIKE_CLOSE,
    "recent spikes closing price": COL_SPIKE_CLOSE,
    "recent spike's closing price": COL_SPIKE_CLOSE,
    "current market price": COL_CURRENT_PRICE,
    "current price": COL_CURRENT_PRICE,
    "entry setup?": COL_ENTRY_SETUP,
    "price stabilized?": COL_PRICE_STABILIZED,
    "price stabilized": COL_PRICE_STABILIZED,
}


def _norm_header(h: Any) -> str:
    if h is None:
        return ""
    s = str(h).strip().lower()
    s = s.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", s)


def canonical_header(h: Any) -> str:
    n = _norm_header(h)
    if not n:
        return ""
    return _HEADER_ALIASES.get(n, str(h).strip() if h is not None else "")


def ticker_analysis_config() -> dict[str, Any]:
    import os

    cfg = load_yaml(PROJECT_ROOT / "config" / "ticker_analysis.yaml")
    raw = os.environ.get("TICKER_ANALYSIS_XLSX", "").strip() or cfg.get(
        "spreadsheet_path"
    ) or "data/Stocks.xlsx"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    cfg["spreadsheet_path"] = p
    cfg["sheet_name"] = (
        os.environ.get("TICKER_ANALYSIS_SHEET", "").strip()
        or cfg.get("sheet_name")
        or "Ticker_Analysis"
    )
    cfg["swing_lost_sheet_name"] = (
        os.environ.get("TICKER_ANALYSIS_SWING_LOST_SHEET", "").strip()
        or cfg.get("swing_lost_sheet_name")
        or "Swing lost"
    )
    return cfg


@dataclass
class TickerAnalysisRow:
    row_index: int
    ticker: str
    values: dict[str, Any] = field(default_factory=dict)


def _cell_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _tickers_from_ods(path: Path) -> list[str]:
    try:
        from odf.opendocument import load
        from odf.table import Table, TableRow, TableCell
        from odf.text import P
    except ImportError:
        return []

    ods = path.parent / "Stocks.ods"
    if not ods.is_file():
        return []

    def cell_text(cell: Any) -> str:
        parts: list[str] = []
        for p in cell.getElementsByType(P):
            for child in p.childNodes:
                if hasattr(child, "data"):
                    parts.append(child.data)
        return "".join(parts).strip()

    doc = load(str(ods))
    for t in doc.spreadsheet.getElementsByType(Table):
        if t.getAttribute("name") != "Ticker_Analysis":
            continue
        out: list[str] = []
        for row in t.getElementsByType(TableRow)[1:]:
            cells = row.getElementsByType(TableCell)
            if not cells:
                continue
            sym = cell_text(cells[0]).upper()
            if sym and re.match(r"^[A-Z0-9.-]{1,12}$", sym):
                out.append(sym)
        return out
    return []


def _read_sheet_rows(ws: Any, col_map: dict[str, int]) -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = []
    for row_idx in range(2, (ws.max_row or 1) + 1):
        ticker_val = ws.cell(row_idx, col_map.get(COL_TICKER, 1)).value
        if ticker_val is None:
            continue
        sym = str(ticker_val).strip().upper()
        if not sym or not re.match(r"^[A-Z0-9.-]{1,12}$", sym):
            continue
        row_data: dict[str, Any] = {"__row_index": row_idx, COL_TICKER: sym}
        for canon, col_i in col_map.items():
            if canon == COL_TICKER:
                continue
            row_data[canon] = ws.cell(row_idx, col_i).value
        data.append(row_data)
    return data


def normalize_sheet_layout(ws: Any) -> bool:
    """Rewrite header row and data to DEFAULT_HEADERS column order. Returns True if changed."""
    max_col = max(ws.max_column or 1, len(DEFAULT_HEADERS))
    raw_hdr = [ws.cell(1, c).value for c in range(1, max_col + 1)]
    col_map: dict[str, int] = {}
    for idx, h in enumerate(raw_hdr, start=1):
        canon = canonical_header(h)
        if canon and canon not in col_map:
            col_map[canon] = idx
    first_headers = [
        canonical_header(ws.cell(1, c).value) for c in range(1, len(DEFAULT_HEADERS) + 1)
    ]
    if first_headers == DEFAULT_HEADERS:
        return False
    rows = _read_sheet_rows(ws, col_map)
    changed = False
    for col, hdr in enumerate(DEFAULT_HEADERS, start=1):
        if ws.cell(1, col).value != hdr:
            ws.cell(1, col, hdr)
            changed = True
    for i, row_data in enumerate(rows, start=2):
        sym = row_data[COL_TICKER]
        ws.cell(i, 1, sym)
        for col, hdr in enumerate(DEFAULT_HEADERS[1:], start=2):
            cell = ws.cell(i, col, row_data.get(hdr))
            _apply_cell_format(cell, hdr)
    # Clear leftover columns from old layout
    for row_idx in range(1, (ws.max_row or 1) + 1):
        for col in range(len(DEFAULT_HEADERS) + 1, max_col + 1):
            if ws.cell(row_idx, col).value is not None:
                ws.cell(row_idx, col, None)
                changed = True
    return changed or bool(rows)


def _create_analysis_sheet(wb: Any, sheet_name: str, *, seed_tickers: list[str] | None = None) -> None:
    ws = wb.create_sheet(sheet_name)
    for col, hdr in enumerate(DEFAULT_HEADERS, start=1):
        hdr_cell = ws.cell(1, col, hdr)
        _apply_cell_format(hdr_cell, hdr)
    if seed_tickers:
        for i, sym in enumerate(seed_tickers, start=2):
            ws.cell(i, 1, sym)


def ensure_swing_lost_sheet(wb: Any, swing_sheet_name: str) -> None:
    """Create Swing lost tab with the same headers as Ticker_Analysis if missing."""
    if swing_sheet_name in wb.sheetnames:
        return
    _create_analysis_sheet(wb, swing_sheet_name)


def _last_data_row(ws: Any) -> int:
    last = 1
    for row_idx in range(2, (ws.max_row or 1) + 1):
        val = ws.cell(row_idx, 1).value
        if val is None:
            continue
        if str(val).strip():
            last = row_idx
    return last


def _write_full_row(ws: Any, row_index: int, values: dict[str, Any]) -> None:
    for col, hdr in enumerate(DEFAULT_HEADERS, start=1):
        val = values.get(hdr)
        if hdr == COL_TICKER and val is not None:
            val = str(val).strip().upper()
        cell = ws.cell(row_index, col)
        if hdr == COL_SPIKE_DATE and isinstance(val, date):
            cell.value = val
        else:
            cell.value = val
        _apply_cell_format(cell, hdr)


def move_rows_to_swing_lost_sheet(
    path: Path,
    *,
    source_sheet: str,
    swing_sheet: str,
    rows: list[tuple[int, dict[str, Any]]],
) -> int:
    """
    Append full rows to swing_sheet and delete them from source_sheet (high row first).
    Each values dict uses canonical column names (DEFAULT_HEADERS).
    """
    if not rows:
        return 0

    wb = load_workbook(path)
    try:
        if source_sheet not in wb.sheetnames:
            raise ValueError(f"Sheet {source_sheet!r} not in {path.name}")
        ensure_swing_lost_sheet(wb, swing_sheet)
        ws_src = wb[source_sheet]
        ws_sl = wb[swing_sheet]
        next_row = _last_data_row(ws_sl) + 1

        for _src_row, values in rows:
            _write_full_row(ws_sl, next_row, values)
            next_row += 1

        for src_row, _ in sorted(rows, key=lambda x: x[0], reverse=True):
            ws_src.delete_rows(src_row, 1)

        wb.save(path)
        return len(rows)
    finally:
        wb.close()


def ensure_ticker_analysis_sheet(xlsx_path: Path, sheet_name: str) -> None:
    """Create Ticker_Analysis sheet with headers + tickers if missing."""
    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)

    cfg = ticker_analysis_config()
    swing_sheet = str(cfg.get("swing_lost_sheet_name") or "Swing lost")

    wb = load_workbook(xlsx_path)
    try:
        ensure_swing_lost_sheet(wb, swing_sheet)
        if sheet_name not in wb.sheetnames:
            tickers = _tickers_from_ods(xlsx_path)
            _create_analysis_sheet(wb, sheet_name, seed_tickers=tickers)
            wb.save(xlsx_path)
            return
        ws = wb[sheet_name]
        if normalize_sheet_layout(ws):
            wb.save(xlsx_path)
    finally:
        wb.close()


def load_ticker_analysis_rows(
    xlsx_path: Path | None = None,
    sheet_name: str | None = None,
) -> tuple[dict[str, int], list[TickerAnalysisRow]]:
    cfg = ticker_analysis_config()
    path = xlsx_path or cfg["spreadsheet_path"]
    sheet = sheet_name or cfg["sheet_name"]
    ensure_ticker_analysis_sheet(path, sheet)

    wb = load_workbook(path, read_only=False, data_only=True)
    try:
        ws = wb[sheet]
        max_col = max(ws.max_column or 1, len(DEFAULT_HEADERS))
        raw_hdr = [ws.cell(1, c).value for c in range(1, max_col + 1)]
        col_map: dict[str, int] = {hdr: i + 1 for i, hdr in enumerate(DEFAULT_HEADERS)}

        rows: list[TickerAnalysisRow] = []
        for row_idx in range(2, (ws.max_row or 1) + 1):
            ticker_val = ws.cell(row_idx, col_map.get(COL_TICKER, 1)).value
            if ticker_val is None:
                continue
            sym = str(ticker_val).strip().upper()
            if not sym or not re.match(r"^[A-Z0-9.-]{1,12}$", sym):
                continue
            values: dict[str, Any] = {}
            for canon, col_i in col_map.items():
                values[canon] = ws.cell(row_idx, col_i).value
            rows.append(TickerAnalysisRow(row_index=row_idx, ticker=sym, values=values))
        return col_map, rows
    finally:
        wb.close()


_NUM_FORMATS: dict[str, str] = {
    COL_SPIKE_DATE: "yyyy-mm-dd",
    COL_SPIKE_PCT: "0.00",
    COL_SPIKE_OPEN: "0.00",
    COL_SPIKE_CLOSE: "0.00",
    COL_CURRENT_PRICE: "0.00",
    COL_PRICE_PCT: "0.00",
    COL_VOL_CONTRACTED: "0.00",
}


def _apply_cell_format(cell: Any, key: str) -> None:
    fmt = _NUM_FORMATS.get(key)
    if fmt:
        cell.number_format = fmt


def write_row_updates(
    path: Path,
    sheet_name: str,
    col_map: dict[str, int],
    row: TickerAnalysisRow,
    updates: dict[str, Any],
) -> None:
    wb = load_workbook(path)
    try:
        ws = wb[sheet_name]
        for key, val in updates.items():
            col = col_map.get(key)
            if col is None:
                continue
            cell = ws.cell(row.row_index, col)
            if key == COL_SPIKE_DATE and isinstance(val, date):
                cell.value = val
            else:
                cell.value = val
            _apply_cell_format(cell, key)
            row.values[key] = val
        wb.save(path)
    finally:
        wb.close()


def spike_date_from_row(row: TickerAnalysisRow) -> date | None:
    d = _cell_date(row.values.get(COL_SPIKE_DATE))
    if d is not None and d.year < 2020:
        return None
    return d


def spike_date_is_empty(row: TickerAnalysisRow) -> bool:
    return _cell_date(row.values.get(COL_SPIKE_DATE)) is None
