"""
Streamlit UI for on-demand daily episodal pipeline runs.
"""

from __future__ import annotations

import os
from datetime import date, datetime

import streamlit as st
from zoneinfo import ZoneInfo

from src.analysis.ep_watchlist import watchlist_xlsx_path
from src.workflow.daily_episodal_pipeline import (
    default_report_ymd,
    run_daily_episodal_pipeline,
    smtp_configured,
)


def _default_report_date() -> date:
    tz_name = os.environ.get("DAILY_JOBS_TZ", "America/New_York")
    return datetime.now(ZoneInfo(tz_name)).date()


def render_daily_pipeline_page() -> None:
    st.header("Daily episodal pipeline")
    st.caption(
        "Robinhood screener → episodal pivot workbook → summary + digest emails → "
        "DuckDB ingest (if enabled) → **EP watchlist** tab in Stocks.xlsx."
    )

    col_a, col_b = st.columns(2)
    with col_a:
        if smtp_configured():
            st.success("SMTP is configured for email.")
        else:
            st.error(
                "SMTP is not configured. Set SMTP_HOST, SMTP_PORT, SMTP_USER, "
                "SMTP_PASSWORD, and SMTP_FROM in `.env`."
            )
    with col_b:
        wl_path = watchlist_xlsx_path()
        if wl_path.is_file():
            st.caption(f"Watchlist workbook: `{wl_path}`")
        else:
            st.warning(f"Watchlist workbook not found: `{wl_path}`")

    st.markdown(
        "**Requirements:** logged-in Robinhood session in Playwright profile; Mac must be "
        "unlocked for the browser step. Typical runtime **15–30+ minutes** "
        "(screener wait defaults to `SCHEDULED_SCREENER_WAIT_SECONDS` in `.env`)."
    )

    report_date = st.date_input(
        "Report date",
        value=_default_report_date(),
        help="NYSE calendar date for pivot metrics and screener file discovery (YYYYMMDD).",
    )
    ymd = report_date.strftime("%Y%m%d")
    is_today = ymd == default_report_ymd()
    st.caption(
        f"Pivot uses `data/robinhood_screener_{ymd}*` (newest file for that date). "
        f"Timezone for “today”: `DAILY_JOBS_TZ` (default America/New_York)."
    )

    run_screener = st.checkbox(
        "Run Robinhood screener",
        value=is_today,
        help="Capture a fresh screener export. For past dates, leave unchecked and ensure the file exists.",
    )
    skip_marker = st.checkbox(
        "Skip launchd success marker",
        value=True,
        help="Recommended for manual runs so scheduled slots are not blocked for today.",
    )
    pm_watchlist = st.checkbox(
        "Append EP watchlist (PM selection rules)",
        value=True,
        help="Top gap-close leaders + pivot TRUE/blank tickers → EP watchlist sheet.",
    )

    run_clicked = st.button(
        "Run full pipeline now",
        type="primary",
        disabled=st.session_state.get("episodal_pipeline_running", False),
        help="Starts screener, pivot, emails, spreadsheet watchlist, and warehouse ingest.",
    )

    if run_clicked:
        st.session_state["episodal_pipeline_running"] = True
        progress = st.progress(0.05, text="Pipeline running…")
        log_box = st.empty()
        log_lines: list[str] = []

        def _log(msg: str) -> None:
            log_lines.append(msg)
            log_box.code("\n".join(log_lines[-40:]), language=None)

        _log("Starting pipeline (keep this tab open)…")
        progress.progress(0.1, text="Robinhood screener…")

        try:
            result = run_daily_episodal_pipeline(
                skip_ok_marker=skip_marker,
                pm_watchlist=pm_watchlist,
                report_date=ymd,
                run_screener=run_screener,
            )
            for line in result.log_lines:
                _log(line)
            progress.progress(1.0, text="Finished")
            st.session_state["episodal_pipeline_last_result"] = {
                "success": result.success,
                "summary": result.summary,
                "exit_code": result.exit_code,
                "report_ymd": result.report_ymd,
                "screener_ran": result.screener_ran,
                "pivot_xlsx": str(result.pivot_xlsx) if result.pivot_xlsx else "",
                "watchlist_rows": result.watchlist_rows,
                "warehouse_snapshots": result.warehouse_snapshots,
                "warehouse_bars": result.warehouse_bars,
                "screener_stdout": result.screener_stdout,
                "screener_stderr": result.screener_stderr,
                "report_stdout": result.report_stdout,
                "report_stderr": result.report_stderr,
            }
            if result.success:
                st.success(result.summary or "Pipeline completed.")
            else:
                st.error(result.summary or f"Pipeline failed (exit {result.exit_code}).")
        except Exception as exc:
            progress.progress(1.0, text="Failed")
            st.error(f"Pipeline error: {exc}")
            st.session_state["episodal_pipeline_last_result"] = {
                "success": False,
                "summary": str(exc),
                "exit_code": 1,
                "pivot_xlsx": "",
                "watchlist_rows": 0,
                "warehouse_snapshots": 0,
                "warehouse_bars": 0,
                "screener_stdout": "",
                "screener_stderr": "",
                "report_stdout": "",
                "report_stderr": "",
            }
        finally:
            st.session_state["episodal_pipeline_running"] = False

    last = st.session_state.get("episodal_pipeline_last_result")
    if last:
        _render_result(last)


def _render_result(data: dict | None) -> None:
    if not data:
        return
    st.subheader("Last run")
    if data.get("success"):
        st.success(data.get("summary") or "OK")
    else:
        st.error(data.get("summary") or "Failed")
    c1, c2, c3 = st.columns(3)
    c1.metric("Watchlist rows", data.get("watchlist_rows", 0))
    c2.metric("Snapshots ingested", data.get("warehouse_snapshots", 0))
    c3.metric("Bars ingested", data.get("warehouse_bars", 0))
    if data.get("report_ymd"):
        st.caption(
            f"Report date: **{data['report_ymd']}** · "
            f"Screener: {'yes' if data.get('screener_ran') else 'skipped'}"
        )
    if data.get("pivot_xlsx"):
        st.caption(f"Pivot workbook: `{data['pivot_xlsx']}`")
    with st.expander("Screener output"):
        st.text((data.get("screener_stdout") or "") + (data.get("screener_stderr") or ""))
    with st.expander("Pivot report output"):
        st.text((data.get("report_stdout") or "") + (data.get("report_stderr") or ""))
