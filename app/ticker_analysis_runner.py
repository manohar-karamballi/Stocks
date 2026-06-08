"""
Streamlit UI for Ticker_Analysis: LLM step matrix + batch run.

Run from project root:
  streamlit run app/ticker_analysis_runner.py
"""

from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from src.analysis import ema9_screener

# Streamlit keeps imported modules in sys.modules across reruns; reload so new
# ema9_screener helpers (e.g. matrix styling) appear without restarting the server.
ema9_screener = importlib.reload(ema9_screener)

_EMA9_REQUIRED = (
    "scan_ticker_analysis_ema9_dual",
    "style_distance_band_return_matrix",
)
_missing_ema9 = [name for name in _EMA9_REQUIRED if not hasattr(ema9_screener, name)]
if _missing_ema9:
    raise ImportError(
        "src/analysis/ema9_screener.py is missing: "
        + ", ".join(_missing_ema9)
        + ". Save the latest file and restart Streamlit."
    )
from src.analysis.ticker_analysis import run_ticker_analysis
from src.analysis.ticker_analysis_llm_matrix import (
    DEFAULT_MATRIX_PATH,
    STATUSES,
    STEP_LABELS,
    STEPS,
    LlmMatrix,
    load_matrix,
    save_matrix,
    validate_matrix,
)
from src.analysis.ticker_analysis_sheet import (
    ensure_ticker_analysis_sheet,
    load_ticker_analysis_rows,
    ticker_analysis_config,
)
_APP_DIR = ROOT / "app"
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))
from daily_pipeline_ui import render_daily_pipeline_page
from llm_ui import active_llm_status_line, render_llm_sidebar

load_dotenv(ROOT / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


def _matrix_from_session() -> LlmMatrix:
    matrix: LlmMatrix = {}
    for status in STATUSES:
        matrix[status] = {}
        for step in STEPS:
            key = f"matrix_{status}_{step}"
            matrix[status][step] = bool(st.session_state.get(key, False))
    return validate_matrix(matrix)


def _init_matrix_widgets(matrix: LlmMatrix) -> None:
    for status in STATUSES:
        for step in STEPS:
            key = f"matrix_{status}_{step}"
            if key not in st.session_state:
                st.session_state[key] = bool(matrix.get(status, {}).get(step, False))


def _render_ema_session_returns_block(
    results: list,
    *,
    heading: str,
    caption: str,
    count_label: str,
    table_scope: str,
) -> None:
    """Prior-session-style table + [−1,+1] metric, best band, and distance matrix."""
    st.markdown(heading)
    st.caption(caption)
    st.success(count_label)
    if not results:
        st.info("No tickers in pool for this session.")
        return
    st.dataframe(
        pd.DataFrame(
            ema9_screener.results_to_records(results, include_returns=True)
        ),
        use_container_width=True,
        hide_index=True,
    )
    m1, n1 = ema9_screener.portfolio_return_distance_band(
        results, lo=-1.0, hi=1.0
    )
    c1, c2 = st.columns(2)
    with c1:
        if m1 is not None:
            st.metric(
                "Equal-weight return (distance ∈ [−1%, +1%])",
                f"{m1:.2f}%",
                help=(
                    f"{n1} {table_scope} ticker(s) with pct_from_ema_bar_low in [−1, +1]."
                ),
            )
        else:
            st.metric(
                "Equal-weight return (distance ∈ [−1%, +1%])",
                "—",
                help="No rows in band with a computed return.",
            )
    best = ema9_screener.best_distance_band_on_grid(results)
    with c2:
        if best is not None:
            st.metric(
                f"Best band [{best.lo:g}%, {best.hi:g}%]",
                f"{best.mean_return_pct:.2f}%",
                help=(
                    f"{best.n} {table_scope} ticker(s); grid −2%…+2% in 0.5% steps, "
                    "all lo ≤ hi pairs."
                ),
            )
        else:
            st.metric(
                "Best band (grid −2%…+2%)",
                "—",
                help="No rows with a computed return.",
            )
    st.markdown("##### Distance band return matrix")
    st.caption(
        "Rows = band low (%), columns = band high (%), on `pct_from_ema_bar_low`. "
        f"Each cell is the equal-weight mean **returns_pct** for {table_scope} tickers in "
        "[row, column]. **NA** when row ≥ column (including row = column). "
        "Thick **green** column border = highest column average return; thick **red** = lowest."
    )
    band_mat = ema9_screener.distance_band_return_matrix(results)
    st.dataframe(
        ema9_screener.style_distance_band_return_matrix(band_mat),
        use_container_width=True,
    )


def _render_aggregated_backtest_matrix(
    bt: ema9_screener.EmaDistanceBacktestResult,
    *,
    lookback_label: str,
) -> None:
    """Combined distance-band matrix across all backtest observations."""
    obs = bt.observations
    st.markdown("##### Combined distance band return matrix")
    st.caption(
        f"Equal-weight mean **returns_pct** pooled across **{len(obs)}** observation(s) "
        f"from **{len(bt.session_days)}** signal session(s) ({lookback_label}). "
        "Same band grid and color rules as per-session matrices below."
    )
    if not obs:
        st.info("No observations in pool for this lookback window.")
        return

    m1, n1 = ema9_screener.mean_return_for_observations(obs, -1.0, 1.0)
    best = ema9_screener.best_distance_band_for_observations(obs)
    c1, c2 = st.columns(2)
    with c1:
        if m1 is not None:
            st.metric(
                "Equal-weight return (distance ∈ [−1%, +1%])",
                f"{m1:.2f}%",
                help=f"{n1} pooled observation(s) with pct_from_ema_bar_low in [−1, +1].",
            )
        else:
            st.metric("Equal-weight return (distance ∈ [−1%, +1%])", "—")
    with c2:
        if best is not None:
            st.metric(
                f"Best band [{best.lo:g}%, {best.hi:g}%]",
                f"{best.mean_return_pct:.2f}%",
                help=f"{best.n} pooled observation(s) in band.",
            )
        else:
            st.metric("Best band (grid −2%…+2%)", "—")

    band_mat = ema9_screener.distance_band_return_matrix_observations(obs)
    st.dataframe(
        ema9_screener.style_distance_band_return_matrix(band_mat),
        use_container_width=True,
    )


def _backtest_lookback_from_choice(choice: str) -> tuple[int | None, int, str]:
    """Map UI label to (n_sessions, min_pool_tickers, summary label)."""
    if choice.startswith("Max"):
        min_n = ema9_screener.BACKTEST_MIN_POOL_TICKERS
        return None, min_n, f"max history, ≥{min_n} tickers per session"
    n = int(choice.split()[0])
    return n, ema9_screener.BACKTEST_MIN_POOL_TICKERS, f"last {n} signal session(s)"


def _render_backtest_partition_summary(
    bt: ema9_screener.EmaDistanceBacktestResult,
) -> None:
    """Final summary: how often each EMA band was the session's highest-return partition."""
    st.markdown("##### Backtest summary")
    sessions_scored = sum(1 for day in bt.session_days if day.best_band is not None)
    st.caption(
        f"For each distance band on the −2%…+2% grid, how many of **{sessions_scored}** "
        "scored session(s) had that band as the highest equal-weight mean return."
    )
    summary = ema9_screener.backtest_best_band_win_summary(bt)
    if sessions_scored == 0:
        st.info("No sessions with a computed best band in this lookback window.")
        return
    st.dataframe(summary, use_container_width=True, hide_index=True)


def _page_ema9_screener(path: Path, sheet: str) -> None:
    st.subheader("Near rising 9-day EMA")
    st.caption(
        "Yahoo daily bars (auto-adjusted OHLC). No LLM; spreadsheet is not updated. "
        "**Swing lost** tickers are skipped (live check vs spike data). "
        "`Status` and `Entry setup?` are shown from the sheet. Match: "
        "(**bar low** = min of open, close, low, high within % of EMA9 **or** EMA9 within the "
        "session candle min–max of O/C/L/H) **and** EMA9 rising for the last 3 sessions."
    )
    max_pct = st.slider(
        "Max |bar_low − EMA9| / EMA9 (%)",
        min_value=1.0,
        max_value=5.0,
        value=2.0,
        step=0.1,
    )
    report_date = st.date_input("Session date (NYSE)", value=ema9_screener.today_ny())

    with st.expander("Past sessions — distance band backtest (Yahoo only, no LLM)", expanded=False):
        lookback_choice = st.radio(
            "Lookback window",
            options=[
                "5 sessions",
                "10 sessions",
                "20 sessions",
                f"Max history (≥{ema9_screener.BACKTEST_MIN_POOL_TICKERS} tickers per session)",
            ],
            horizontal=True,
            key="ema9_backtest_lookback",
        )
        n_sessions, min_pool, lookback_label = _backtest_lookback_from_choice(lookback_choice)
        st.caption(
            "Spreadsheet tickers only. **Pool:** `pct_from_ema_bar_low` between **−2% and +2%** on each "
            "signal day (no near-EMA / rising-EMA filter). **Return:** buy that day’s close, sell the "
            "**next** NYSE session close. A **combined matrix** pools all observations in the window; "
            "per-session tables follow below."
        )
        bt_clicked = st.button(
            "Run distance backtest",
            disabled=st.session_state.get("ema9_backtest_in_progress", False),
        )
        if bt_clicked:
            st.session_state["ema9_backtest_in_progress"] = True
            _, bt_rows = load_ticker_analysis_rows(path, sheet)
            bt_progress = st.progress(0.0, text="Backtest starting…")
            try:

                def _bt_progress(ticker: str, done: int, total: int) -> None:
                    frac = done / total if total else 1.0
                    bt_progress.progress(frac, text=f"Backtest: {ticker} ({done}/{total})")

                bt = ema9_screener.backtest_distance_band_pool(
                    bt_rows,
                    report_date=report_date,
                    n_sessions=n_sessions,
                    min_pool_tickers=min_pool,
                    on_progress=_bt_progress,
                )
                bt_progress.progress(1.0, text="Backtest done")
                total_obs = len(bt.observations)
                dates_label = ", ".join(d.isoformat() for d in bt.signal_session_dates) or "—"
                st.info(
                    f"**{total_obs}** observation(s) across **{len(bt.session_days)}** session(s) "
                    f"({lookback_label}) from **{bt.n_tickers}** spreadsheet ticker(s). "
                    f"Signal dates: {dates_label}."
                )
                _render_aggregated_backtest_matrix(bt, lookback_label=lookback_label)
                per_session_expanded = len(bt.session_days) <= 5
                for day in bt.session_days:
                    with st.expander(
                        f"Signal session {day.signal_date.isoformat()} "
                        f"→ exit {day.exit_date.isoformat()} "
                        f"({len(day.pool_results)} ticker(s))",
                        expanded=per_session_expanded,
                    ):
                        _render_ema_session_returns_block(
                            day.pool_results,
                            heading="Per-session detail",
                            caption=(
                                "Pool: spreadsheet tickers with `pct_from_ema_bar_low` in **[−2%, +2%]** "
                                "on this signal day. **returns_pct**: buy this session’s close, sell the "
                                "next session close."
                            ),
                            count_label=(
                                f"{len(day.pool_results)} ticker(s) in pool for this session."
                            ),
                            table_scope="pool-table",
                        )
                _render_backtest_partition_summary(bt)
            finally:
                st.session_state["ema9_backtest_in_progress"] = False

    scan_clicked = st.button(
        "Scan for near 9-day EMA",
        type="primary",
        disabled=st.session_state.get("ema9_scan_in_progress", False),
    )
    if not scan_clicked:
        return

    st.session_state["ema9_scan_in_progress"] = True
    _, rows = load_ticker_analysis_rows(path, sheet)
    progress = st.progress(0.0, text="Starting…")
    try:

        def _on_progress(ticker: str, done: int, total: int) -> None:
            frac = done / total if total else 1.0
            progress.progress(frac, text=f"Yahoo: {ticker} ({done}/{total})")

        out = ema9_screener.scan_ticker_analysis_ema9_dual(
            rows,
            report_date=report_date,
            max_pct_from_ema=max_pct,
            on_progress=_on_progress,
        )
        progress.progress(1.0, text="Done")

        st.caption(
            f"Calendar date **{report_date}**: the first table is each stock’s latest NYSE session "
            f"on or before that date; the second table is the **prior** NYSE session (e.g. if today is "
            f"May 27, prior is typically May 26). Session dates are shown per row."
        )

        st.markdown("#### Current session")
        st.caption(
            "Today’s (or latest) NYSE bar: bar low vs EMA9 for proximity, or EMA9 within the full "
            "O/C/L/H range, with EMA9 rising over the prior 3 sessions."
        )
        st.success(
            f"{len(out.current_matches)} match(es) of {len(rows)} ticker(s) for the current session."
        )
        if out.current_matches:
            st.dataframe(
                pd.DataFrame(ema9_screener.results_to_records(out.current_matches)),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No tickers matched for the current session.")

        _render_ema_session_returns_block(
            out.prior_matches,
            heading="#### Prior business session",
            caption=(
                "Previous NYSE session: same bar-low / full-candle rules using that day’s OHLC and EMA9 "
                "(not today’s bar). **returns_pct**: buy at that session’s close, sell at the "
                "current session close (equal-weight summaries below use only rows in this table)."
            ),
            count_label=(
                f"{len(out.prior_matches)} match(es) of {len(rows)} ticker(s) for the prior session."
            ),
            table_scope="prior-table",
        )

        if out.excluded_swing_lost:
            with st.expander(f"Excluded — swing lost ({len(out.excluded_swing_lost)})"):
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "ticker": s.ticker,
                                "status": s.status,
                                "entry_setup": s.entry_setup,
                                "reason": s.reason,
                            }
                            for s in out.excluded_swing_lost
                        ]
                    ),
                    use_container_width=True,
                    hide_index=True,
                )

        skipped_all = out.current_skipped + out.prior_skipped
        if skipped_all:
            seen: set[tuple[str, str]] = set()
            unique_skips = []
            for s in skipped_all:
                key = (s.ticker, s.reason)
                if key not in seen:
                    seen.add(key)
                    unique_skips.append(s)
            with st.expander(f"Skipped / no data ({len(unique_skips)})"):
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "ticker": s.ticker,
                                "status": s.status,
                                "entry_setup": s.entry_setup,
                                "reason": s.reason,
                            }
                            for s in unique_skips
                        ]
                    ),
                    use_container_width=True,
                    hide_index=True,
                )
    finally:
        st.session_state["ema9_scan_in_progress"] = False


def main() -> None:
    st.set_page_config(page_title="Ticker Analysis Runner", layout="wide")
    st.title("Ticker Analysis")

    cfg = ticker_analysis_config()
    path = cfg["spreadsheet_path"]
    sheet = cfg["sheet_name"]

    try:
        ensure_ticker_analysis_sheet(path, sheet)
    except FileNotFoundError as exc:
        st.error(str(exc))
        return

    matrix = load_matrix()
    _init_matrix_widgets(matrix)

    with st.sidebar:
        render_llm_sidebar()
        st.divider()
        st.subheader("Run settings")
        st.caption(f"Workbook: `{path}`")
        st.caption(f"Sheet: `{sheet}`")
        max_tickers = st.number_input(
            "Max tickers (0 = all)",
            min_value=0,
            value=0,
            step=1,
        )
        ticker_filter = st.text_input(
            "Ticker filter (comma-separated, optional)"
        ).strip()
        st.caption(f"Matrix file: `{DEFAULT_MATRIX_PATH}`")

    page = st.sidebar.radio(
        "Page",
        ["Near 9-day EMA", "LLM batch run", "Daily pipeline"],
        index=0,
    )

    if page == "Daily pipeline":
        render_daily_pipeline_page()
        return

    if page == "Near 9-day EMA":
        _page_ema9_screener(path, sheet)
        return

    st.subheader("LLM step matrix")
    st.info(f"**Active model:** {active_llm_status_line()}")
    st.caption(
        "Check a cell to call the active LLM for that step when a ticker is in that status. "
        "Unchecked cells leave existing spreadsheet values unchanged."
    )

    header_cols = st.columns([2] + [1] * len(STEPS))
    header_cols[0].markdown("**Status**")
    for i, step in enumerate(STEPS):
        header_cols[i + 1].markdown(f"**{STEP_LABELS[step]}**")

    for status in STATUSES:
        cols = st.columns([2] + [1] * len(STEPS))
        cols[0].write(status)
        for i, step in enumerate(STEPS):
            key = f"matrix_{status}_{step}"
            with cols[i + 1]:
                st.checkbox(
                    STEP_LABELS[step],
                    key=key,
                    label_visibility="collapsed",
                )

    btn_col1, btn_col2, _ = st.columns([1, 1, 3])
    with btn_col1:
        save_clicked = st.button("Save matrix to config")
    with btn_col2:
        run_clicked = st.button(
            "Start evaluating stocks",
            type="primary",
            disabled=st.session_state.get("run_in_progress", False),
        )

    if save_clicked:
        saved = save_matrix(_matrix_from_session())
        st.success(f"Saved matrix to `{saved}`")

    if run_clicked:
        st.session_state["run_in_progress"] = True
        llm_matrix = _matrix_from_session()
        filt: set[str] | None = None
        if ticker_filter:
            filt = {t.strip().upper() for t in ticker_filter.split(",") if t.strip()}
        max_n = int(max_tickers) if max_tickers > 0 else None

        progress = st.progress(0.0, text="Starting…")
        log_box = st.empty()

        def _on_done(ticker: str, done: int, total: int) -> None:
            frac = done / total if total else 1.0
            progress.progress(frac, text=f"Processed {ticker} ({done}/{total})")

        try:
            processed, moved = run_ticker_analysis(
                max_tickers=max_n,
                tickers_filter=filt,
                llm_matrix=llm_matrix,
                on_ticker_done=_on_done,
            )
            progress.progress(1.0, text="Done")
            swing_tab = cfg.get("swing_lost_sheet_name") or "Swing lost"
            msg = f"Processed {processed} ticker(s). Updates written to `{path}`."
            if moved:
                msg += f" Moved {moved} Swing lost ticker(s) to `{swing_tab}`."
            log_box.success(msg)
        except Exception as exc:
            progress.empty()
            log_box.error(f"Run failed: {exc}")
            raise
        finally:
            st.session_state["run_in_progress"] = False


if __name__ == "__main__":
    main()
