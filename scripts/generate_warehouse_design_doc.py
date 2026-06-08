#!/usr/bin/env python3
"""Generate MS Word design document for the Stocks data warehouse."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt

OUTPUT = ROOT / "docs" / "Stocks_Data_Warehouse_Design.docx"


def _heading(doc: Document, text: str, level: int = 1) -> None:
    doc.add_heading(text, level=level)


def _para(doc: Document, text: str) -> None:
    p = doc.add_paragraph(text)
    p.paragraph_format.space_after = Pt(6)


def _bullet(doc: Document, items: list[str]) -> None:
    for item in items:
        doc.add_paragraph(item, style="List Bullet")


def build_document() -> Document:
    doc = Document()
    title = doc.add_heading("Stocks Data Warehouse — Design Document", 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    _para(doc, f"Version 1.0 | Generated {date.today().isoformat()}")
    _para(doc, "Project: Stock Price Spike Predictor / Episodal workflow")
    _para(doc, "Scope: DuckDB persistence, batch ingestion, Streamlit dashboard, migration from Excel.")

    _heading(doc, "1. Document control")
    _bullet(
        doc,
        [
            "Author: Generated from repository implementation",
            "Status: Initial release",
            "Audience: Developer / operator (personal use; extensible to multi-user)",
        ],
    )

    _heading(doc, "2. Requirements")
    _heading(doc, "2.1 Functional", 2)
    _bullet(
        doc,
        [
            "Persist daily OHLCV bars per tracked symbol for timeline charts.",
            "Store episodal pivot snapshots per batch run with evolving metrics (JSON).",
            "Record PM watchlist events (EP/Surge, gap %, open/close, AI reason).",
            "Import legacy data from data/Stocks.xlsx (EP watchlist sheet).",
            "Web UI to review, filter watchlist and snapshots, view candlestick charts.",
            "Dual-write to Excel during transition; retire via EP_WATCHLIST_DUAL_WRITE_XLSX=0.",
        ],
    )
    _heading(doc, "2.2 Non-functional", 2)
    _bullet(
        doc,
        [
            "Local-first: single DuckDB file under data/warehouse/.",
            "Idempotent upserts on natural keys (symbol, trade_date, run_id).",
            "Schema evolution via metrics_json without breaking ingest.",
            "Future migration path to PostgreSQL/Timescale or NoSQL without changing UI contracts.",
        ],
    )

    _heading(doc, "3. Architecture")
    _para(
        doc,
        "Layers: (1) Ingestion — existing Robinhood screener and episodal pivot batches; "
        "(2) Storage — DuckDB via src/storage; (3) Presentation — Streamlit app/dashboard.py.",
    )
    _para(
        doc,
        "Data flow: run_daily_episodal_jobs.py → episodal_pivot_*.xlsx → ingest_pivot_workbook() "
        "→ bars_daily + ticker_snapshots. PM slot → build_pm_watchlist_rows() → watchlist_events "
        "(and optional Excel append).",
    )

    _heading(doc, "4. Component design")
    table = doc.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    hdr = table.rows[0].cells
    hdr[0].text = "Component"
    hdr[1].text = "Path"
    hdr[2].text = "Responsibility"
    rows = [
        ("Schema", "src/storage/schema.sql", "DDL for symbols, bars, snapshots, watchlist, notes, ingest_runs"),
        ("DB access", "src/storage/db.py", "Connection, init_db, WAREHOUSE_PATH"),
        ("Repository", "src/storage/repository.py", "Upserts and Streamlit queries"),
        ("Ingest", "src/storage/ingest.py", "Load pivot xlsx into warehouse"),
        ("Watchlist", "src/analysis/ep_watchlist.py", "Build rows; DB + optional xlsx"),
        ("Daily jobs", "run_daily_episodal_jobs.py", "Screener, pivot, email, warehouse ingest"),
        ("Import", "scripts/import_stocks_xlsx.py", "Historical xlsx → DB"),
        ("Init", "scripts/init_warehouse.py", "Create database file"),
        ("Dashboard", "app/dashboard.py", "Streamlit UI"),
    ]
    for comp, path, resp in rows:
        row = table.add_row().cells
        row[0].text = comp
        row[1].text = path
        row[2].text = resp

    _heading(doc, "5. Data model")
    _bullet(
        doc,
        [
            "symbols(symbol PK): registry",
            "bars_daily(symbol, trade_date, source PK): open, high, low, close, volume",
            "ticker_snapshots(symbol, trade_date, run_id PK): promoted metrics + metrics_json",
            "watchlist_events(symbol, event_date, source_slot PK): PM picks",
            "user_notes(symbol, note_date PK): catalyst, pullback, rating, shape",
            "ingest_runs(run_id PK): audit trail per pivot file",
        ],
    )
    _para(
        doc,
        "High/low on bars from pivot v1: approximated as max/min of open and close when only "
        "last_open and last_close are available. Yahoo backfill may be added later.",
    )

    _heading(doc, "6. Operations")
    _bullet(
        doc,
        [
            "python scripts/init_warehouse.py — create DB",
            "python scripts/import_stocks_xlsx.py — import Excel history",
            "streamlit run app/dashboard.py — local UI (default http://localhost:8501)",
            "WAREHOUSE_ENABLED=1, WAREHOUSE_PATH=data/warehouse/stocks.duckdb",
            "EP_WATCHLIST_DUAL_WRITE_XLSX=1 until spreadsheet retired",
            "Backup: copy data/warehouse/stocks.duckdb",
        ],
    )

    _heading(doc, "7. Future work")
    _bullet(
        doc,
        [
            "Disable Excel dual-write; export on demand from DB",
            "Yahoo 1d backfill for longer chart history",
            "FastAPI + React + auth for external users",
            "PostgreSQL/Timescale or document store migration with dual-write period",
        ],
    )

    doc.add_page_break()
    _heading(doc, "Appendix A — Environment variables")
    _bullet(
        doc,
        [
            "WAREHOUSE_ENABLED, WAREHOUSE_PATH",
            "EP_WATCHLIST_DUAL_WRITE_XLSX, EP_WATCHLIST_ENABLED, EP_WATCHLIST_XLSX",
            "EPISODAL_OK_MARKER_PATH (derives ingest source_slot: am, early, mid, pm)",
        ],
    )

    return doc


def main() -> int:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = build_document()
    doc.save(OUTPUT)
    print(f"Wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
