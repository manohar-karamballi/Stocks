"""
Streamlit dashboard for Stocks DuckDB warehouse.

Run from project root:
  streamlit run app/dashboard.py
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

from src.storage.db import get_warehouse_path, init_db, warehouse_enabled
from src.storage.repository import (
    list_tracked_symbols,
    query_bars_daily,
    query_latest_snapshots,
    query_user_notes,
    query_watchlist_events,
    query_watchlist_markers,
    upsert_user_note,
)
from src.storage.db import get_connection

_APP_DIR = ROOT / "app"
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))
from daily_pipeline_ui import render_daily_pipeline_page

load_dotenv(ROOT / ".env")

st.set_page_config(page_title="Stocks Warehouse", layout="wide")


def _ensure_db() -> None:
    if not get_warehouse_path().is_file():
        init_db()


def page_watchlist() -> None:
    st.header("Watchlist events")
    col1, col2, col3 = st.columns(3)
    with col1:
        date_from = st.date_input("From", value=date.today() - timedelta(days=90))
    with col2:
        date_to = st.date_input("To", value=date.today())
    with col3:
        kind = st.selectbox("Kind", ["", "EP", "Surge"], index=0)
    c4, c5, c6 = st.columns(3)
    with c4:
        min_gap_up = st.number_input("Min gap up %", value=0.0, step=0.5)
    with c5:
        min_gap_close = st.number_input("Min gap close %", value=0.0, step=0.5)
    with c6:
        reason_q = st.text_input("Reason contains")
    sym_filter = st.text_input("Symbol filter").strip().upper() or None

    rows = query_watchlist_events(
        date_from=date_from,
        date_to=date_to,
        kind=kind or None,
        min_gap_up=min_gap_up if min_gap_up > 0 else None,
        min_gap_close=min_gap_close if min_gap_close > 0 else None,
        reason_contains=reason_q or None,
        symbol=sym_filter,
    )
    if not rows:
        st.info("No watchlist events match filters.")
        return
    df = pd.DataFrame(rows)
    st.dataframe(df, use_container_width=True, hide_index=True)


def page_snapshots() -> None:
    st.header("Latest pivot snapshots")
    c1, c2 = st.columns(2)
    with c1:
        pivot_filter = st.selectbox(
            "Potential Episodal Pivot",
            ["All", "TRUE only", "FALSE or blank"],
        )
    with c2:
        min_vol = st.number_input("Min volume vs MA20 ratio", value=0.0, step=0.5)
    sym = st.text_input("Symbol").strip().upper() or None
    pivot_only = None
    if pivot_filter == "TRUE only":
        pivot_only = True
    elif pivot_filter == "FALSE or blank":
        pivot_only = False

    rows = query_latest_snapshots(
        pivot_only=pivot_only,
        min_volume_ratio=min_vol if min_vol > 0 else None,
        symbol=sym,
    )
    if not rows:
        st.info("No snapshots found.")
        return
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def page_symbol() -> None:
    st.header("Symbol chart")
    symbols = list_tracked_symbols()
    if not symbols:
        st.warning("No symbols in warehouse. Run a batch or import script.")
        return
    sym = st.selectbox("Symbol", symbols)
    days = st.slider("Days of history", 30, 730, 180)
    date_to = date.today()
    date_from = date_to - timedelta(days=days)

    bars = query_bars_daily(sym, date_from=date_from, date_to=date_to)
    if not bars:
        st.warning(f"No bars for {sym}. Ingest a pivot report first.")
        return

    df = pd.DataFrame(bars)
    fig = go.Figure(
        data=[
            go.Candlestick(
                x=df["trade_date"],
                open=df["open"],
                high=df["high"],
                low=df["low"],
                close=df["close"],
                name=sym,
            )
        ]
    )
    markers = query_watchlist_markers(sym)
    for m in markers:
        fig.add_vline(
            x=m["event_date"],
            line_dash="dot",
            annotation_text=m.get("kind") or "event",
        )
    fig.update_layout(
        title=f"{sym} daily bars",
        xaxis_title="Date",
        yaxis_title="Price",
        height=500,
    )
    st.plotly_chart(fig, use_container_width=True)
    st.subheader("Bars")
    st.dataframe(df, use_container_width=True, hide_index=True)


def page_notes() -> None:
    st.header("User notes")
    sym = st.text_input("Symbol (blank = all)").strip().upper() or None
    rows = query_user_notes(sym)
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.subheader("Add / update note")
    with st.form("note_form"):
        n_sym = st.text_input("Ticker").strip().upper()
        n_date = st.date_input("Note date", value=date.today())
        catalyst = st.text_area("Catalyst")
        pullback = st.text_input("Pullback")
        rating = st.text_input("Rating")
        shape = st.text_input("Shape")
        extra = st.text_area("Notes")
        submitted = st.form_submit_button("Save")
        if submitted and n_sym:
            con = get_connection()
            try:
                upsert_user_note(
                    con,
                    symbol=n_sym,
                    note_date=n_date,
                    catalyst=catalyst or None,
                    pullback=pullback or None,
                    rating=rating or None,
                    shape=shape or None,
                    notes=extra or None,
                )
            finally:
                con.close()
            st.success(f"Saved note for {n_sym}")
            st.rerun()


def main() -> None:
    if not warehouse_enabled():
        st.error("WAREHOUSE_ENABLED=0. Set WAREHOUSE_ENABLED=1 in .env")
        return
    _ensure_db()
    st.sidebar.title("Stocks Warehouse")
    st.sidebar.caption(str(get_warehouse_path()))
    page = st.sidebar.radio(
        "Navigate",
        ["Watchlist", "Snapshots", "Symbol chart", "Notes", "Run pipeline"],
    )
    if page == "Watchlist":
        page_watchlist()
    elif page == "Snapshots":
        page_snapshots()
    elif page == "Symbol chart":
        page_symbol()
    elif page == "Run pipeline":
        render_daily_pipeline_page()
    else:
        page_notes()


if __name__ == "__main__":
    main()
