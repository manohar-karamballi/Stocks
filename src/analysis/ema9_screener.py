"""
Screen tickers near a rising 9-day EMA using Yahoo Finance daily bars.

No LLM; does not write the spreadsheet. Reads Status and Entry setup? for display;
skips tickers that are swing lost at the scan session (live check vs spike data).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from src.analysis.episodal_pivot import (
    resolve_anchor_trade_date,
    yahoo_daily_ohlcv,
    yahoo_ticker,
)
from src.analysis.ticker_analysis import (
    is_swing_lost_at_anchor,
    resolve_spike_for_row,
)
from src.analysis.ticker_analysis_sheet import (
    COL_ENTRY_SETUP,
    COL_STATUS,
    TickerAnalysisRow,
    ticker_analysis_config,
)

NYSE_TZ = ZoneInfo("America/New_York")
EMA_SPAN = 9
# Grid for best-band search on prior-table rows (pct_from_ema_bar_low).
BAND_GRID_PCT: tuple[float, ...] = (-2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0)
BACKTEST_SESSION_COUNTS: tuple[int, ...] = (5, 10, 20)
BACKTEST_MIN_POOL_TICKERS = 10


@dataclass(frozen=True)
class Ema9ScreenResult:
    ticker: str
    status: str
    entry_setup: str
    session_date: date
    open: float
    high: float
    low: float
    close: float
    bar_low: float
    bar_high: float
    ema9: float
    pct_from_ema: float
    near_ema: bool
    ema_between_oc: bool
    rising_ema: bool
    ema9_d1: float
    ema9_d2: float
    ema9_d3: float
    # Prior row only: buy prior close → sell current session close.
    forward_return_pct: float | None = None

    @property
    def matches(self) -> bool:
        return (self.near_ema or self.ema_between_oc) and self.rising_ema


@dataclass(frozen=True)
class Ema9Skip:
    ticker: str
    status: str
    reason: str
    entry_setup: str = ""


@dataclass(frozen=True)
class Ema9DualScanOutput:
    """Results for current session and prior NYSE session (one Yahoo fetch per ticker)."""

    current_matches: list[Ema9ScreenResult]
    current_skipped: list[Ema9Skip]
    prior_matches: list[Ema9ScreenResult]
    prior_skipped: list[Ema9Skip]
    excluded_swing_lost: list[Ema9Skip]


@dataclass(frozen=True)
class BandReturnSummary:
    lo: float
    hi: float
    mean_return_pct: float
    n: int


@dataclass(frozen=True)
class EmaDistanceObservation:
    """One ticker-day in the distance pool with a measured next-session return."""

    ticker: str
    session_date: date
    exit_date: date
    pct_from_ema: float
    forward_return_pct: float


@dataclass(frozen=True)
class EmaDistanceSessionDay:
    """One signal session in the 5-day pool backtest (table + band stats)."""

    signal_date: date
    exit_date: date
    pool_results: list[Ema9ScreenResult]
    best_band: BandReturnSummary | None
    matrix: pd.DataFrame


@dataclass(frozen=True)
class EmaDistanceBacktestResult:
    """Past N sessions (or max history): pool tickers with pct_from_ema in [-2, 2]."""

    session_days: list[EmaDistanceSessionDay]
    n_tickers: int
    n_sessions_requested: int | None
    min_pool_tickers: int | None = None

    @property
    def observations(self) -> list[EmaDistanceObservation]:
        out: list[EmaDistanceObservation] = []
        for day in self.session_days:
            for r in day.pool_results:
                if r.forward_return_pct is None:
                    continue
                out.append(
                    EmaDistanceObservation(
                        ticker=r.ticker,
                        session_date=day.signal_date,
                        exit_date=day.exit_date,
                        pct_from_ema=r.pct_from_ema,
                        forward_return_pct=r.forward_return_pct,
                    )
                )
        return out

    @property
    def signal_session_dates(self) -> list[date]:
        return [d.signal_date for d in self.session_days]


def today_ny() -> date:
    return datetime.now(NYSE_TZ).date()


def ema9_on_closes(closes: pd.Series) -> pd.Series:
    """9-period exponential moving average on close (span=9, adjust=False)."""
    return closes.astype(float).ewm(span=EMA_SPAN, adjust=False).mean()


def resolve_session_pair(
    trading_dates: list[date], report_date: date
) -> tuple[date | None, date | None]:
    """
    Current session: latest bar on or before report_date.
    Prior session: latest bar strictly before the current session.
    """
    current, _ = resolve_anchor_trade_date(trading_dates, report_date)
    if current is None:
        return None, None
    sd = sorted(set(trading_dates))
    before = [d for d in sd if d < current]
    prior = max(before) if before else None
    return current, prior


def _bar_low(open_px: float, high_px: float, low_px: float, close_px: float) -> float:
    return min(open_px, high_px, low_px, close_px)


def _bar_high(open_px: float, high_px: float, low_px: float, close_px: float) -> float:
    return max(open_px, high_px, low_px, close_px)


def _pct_distance(price: float, ema: float) -> float:
    if ema == 0:
        return 0.0
    return (price - ema) / ema * 100.0


def _rising_ema_at(ema: pd.Series, idx: int) -> bool:
    if idx < 3:
        return False
    e0, e1, e2, e3 = float(ema.iloc[idx]), float(ema.iloc[idx - 1]), float(ema.iloc[idx - 2]), float(
        ema.iloc[idx - 3]
    )
    return e0 > e1 > e2 > e3


def _ema_within_bar(
    open_px: float, high_px: float, low_px: float, close_px: float, ema: float
) -> bool:
    lo = _bar_low(open_px, high_px, low_px, close_px)
    hi = _bar_high(open_px, high_px, low_px, close_px)
    return lo <= ema <= hi


def _screen_df_at_session(
    df: pd.DataFrame,
    sym: str,
    *,
    status: str,
    entry_setup: str,
    session_date: date,
    max_pct_from_ema: float,
) -> Ema9ScreenResult | Ema9Skip:
    idx_list = df.index[df["nyd"] == session_date].tolist()
    if not idx_list:
        return Ema9Skip(
            ticker=sym, status=status, reason="session_row_missing", entry_setup=entry_setup
        )
    idx = int(idx_list[0])
    if idx < 3:
        return Ema9Skip(
            ticker=sym, status=status, reason="insufficient_history", entry_setup=entry_setup
        )

    ema = ema9_on_closes(df["Close"])
    open_px = float(df.loc[idx, "Open"])
    high_px = float(df.loc[idx, "High"])
    low_px = float(df.loc[idx, "Low"])
    close_px = float(df.loc[idx, "Close"])
    bar_low = _bar_low(open_px, high_px, low_px, close_px)
    bar_high = _bar_high(open_px, high_px, low_px, close_px)
    ema_val = float(ema.iloc[idx])
    pct = _pct_distance(bar_low, ema_val)
    near = abs(pct) <= float(max_pct_from_ema)
    between = _ema_within_bar(open_px, high_px, low_px, close_px, ema_val)
    rising = _rising_ema_at(ema, idx)

    return Ema9ScreenResult(
        ticker=sym,
        status=status or "",
        entry_setup=entry_setup or "",
        session_date=session_date,
        open=open_px,
        high=high_px,
        low=low_px,
        close=close_px,
        bar_low=bar_low,
        bar_high=bar_high,
        ema9=ema_val,
        pct_from_ema=pct,
        near_ema=near,
        ema_between_oc=between,
        rising_ema=rising,
        ema9_d1=float(ema.iloc[idx - 1]),
        ema9_d2=float(ema.iloc[idx - 2]),
        ema9_d3=float(ema.iloc[idx - 3]),
    )


def screen_ticker_ema9(
    symbol: str,
    *,
    status: str = "",
    entry_setup: str = "",
    report_date: date | None = None,
    session_date: date | None = None,
    max_pct_from_ema: float = 2.0,
) -> Ema9ScreenResult | Ema9Skip:
    """
    Evaluate one symbol. Uses auto-adjusted Yahoo daily OHLCV.
    Session bar: session_date if set, else latest NY session on or before report_date.
    """
    sym = yahoo_ticker(symbol)
    if not sym:
        return Ema9Skip(ticker=symbol, status=status, reason="invalid_symbol")

    report_date = report_date or today_ny()
    t = yf.Ticker(sym)
    df = yahoo_daily_ohlcv(t)
    if df is None or df.empty:
        return Ema9Skip(ticker=sym, status=status, reason="no_bars")

    if session_date is None:
        anchor, _ = resolve_anchor_trade_date(df["nyd"].tolist(), report_date)
        if anchor is None:
            return Ema9Skip(ticker=sym, status=status, reason="no_session_for_date")
        session_date = anchor

    return _screen_df_at_session(
        df,
        sym,
        status=status,
        entry_setup=entry_setup,
        session_date=session_date,
        max_pct_from_ema=max_pct_from_ema,
    )


def screen_ticker_ema9_dual(
    symbol: str,
    *,
    status: str = "",
    entry_setup: str = "",
    report_date: date | None = None,
    max_pct_from_ema: float = 2.0,
    df: pd.DataFrame | None = None,
) -> tuple[Ema9ScreenResult | Ema9Skip | None, Ema9ScreenResult | Ema9Skip | None]:
    """
    Screen current and prior NYSE sessions in one pass.
    Returns (current_result, prior_result); either may be None if no prior session exists.
    """
    sym = yahoo_ticker(symbol)
    if not sym:
        skip = Ema9Skip(ticker=symbol, status=status, reason="invalid_symbol")
        return skip, skip

    report_date = report_date or today_ny()
    if df is None:
        t = yf.Ticker(sym)
        df = yahoo_daily_ohlcv(t)
    if df is None or df.empty:
        skip = Ema9Skip(ticker=sym, status=status, reason="no_bars")
        return skip, skip

    current_sess, prior_sess = resolve_session_pair(df["nyd"].tolist(), report_date)
    if current_sess is None:
        skip = Ema9Skip(ticker=sym, status=status, reason="no_session_for_date")
        return skip, None

    current = _screen_df_at_session(
        df,
        sym,
        status=status,
        entry_setup=entry_setup,
        session_date=current_sess,
        max_pct_from_ema=max_pct_from_ema,
    )
    if prior_sess is None:
        return current, Ema9Skip(ticker=sym, status=status, reason="no_prior_session")

    prior = _screen_df_at_session(
        df,
        sym,
        status=status,
        entry_setup=entry_setup,
        session_date=prior_sess,
        max_pct_from_ema=max_pct_from_ema,
    )
    return current, prior


def _status_from_row(row: TickerAnalysisRow) -> str:
    raw = row.values.get(COL_STATUS)
    if raw is None:
        return ""
    return str(raw).strip()


def _entry_setup_from_row(row: TickerAnalysisRow) -> str:
    raw = row.values.get(COL_ENTRY_SETUP)
    if raw is None:
        return ""
    return str(raw).strip()


def _collect_match(
    out: Ema9ScreenResult | Ema9Skip | None,
    matches: list[Ema9ScreenResult],
    skipped: list[Ema9Skip],
) -> None:
    if out is None:
        return
    if isinstance(out, Ema9Skip):
        skipped.append(out)
    elif out.matches:
        matches.append(out)


def forward_return_pct(
    prior_close: float,
    current_close: float,
) -> float | None:
    """Return % from buying at prior session close and selling at current session close."""
    if prior_close <= 0:
        return None
    return (current_close - prior_close) / prior_close * 100.0


def _forward_return_for_pair(
    prior: Ema9ScreenResult,
    current: Ema9ScreenResult | Ema9Skip | None,
) -> float | None:
    if not isinstance(current, Ema9ScreenResult):
        return None
    return forward_return_pct(prior.close, current.close)


def _collect_prior_match(
    current: Ema9ScreenResult | Ema9Skip | None,
    prior: Ema9ScreenResult | Ema9Skip | None,
    matches: list[Ema9ScreenResult],
    skipped: list[Ema9Skip],
) -> None:
    if prior is None:
        return
    if isinstance(prior, Ema9Skip):
        skipped.append(prior)
        return
    if not prior.matches:
        return
    ret = _forward_return_for_pair(prior, current)
    matches.append(replace(prior, forward_return_pct=ret))


def iter_distance_bands(
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> Iterator[tuple[float, float]]:
    """All [lo, hi] pairs on grid with lo <= hi (inclusive filter on pct_from_ema)."""
    for i, lo in enumerate(grid):
        for hi in grid[i:]:
            yield lo, hi


def mean_return_in_distance_band(
    results: list[Ema9ScreenResult],
    lo: float,
    hi: float,
) -> tuple[float | None, int]:
    """
    Equal-weight mean forward_return_pct for prior-table rows with
    lo <= pct_from_ema <= hi and a computed return.
    """
    returns: list[float] = []
    for r in results:
        if r.forward_return_pct is None:
            continue
        if lo <= r.pct_from_ema <= hi:
            returns.append(r.forward_return_pct)
    if not returns:
        return None, 0
    return sum(returns) / len(returns), len(returns)


def mean_return_for_observations(
    observations: list[EmaDistanceObservation],
    lo: float,
    hi: float,
) -> tuple[float | None, int]:
    """Equal-weight mean forward_return_pct for observations in [lo, hi] on pct_from_ema."""
    returns = [
        o.forward_return_pct
        for o in observations
        if lo <= o.pct_from_ema <= hi
    ]
    if not returns:
        return None, 0
    return sum(returns) / len(returns), len(returns)


def last_n_signal_sessions(
    trading_dates: list[date],
    anchor: date,
    n: int = 5,
) -> list[tuple[date, date]]:
    """
    Consecutive (signal_date, exit_date) pairs with signal_date <= anchor.

    exit_date is the next NYSE bar after signal_date (1-session hold).
    """
    pairs = all_signal_sessions(trading_dates, anchor)
    if not pairs:
        return []
    return pairs[-n:] if len(pairs) >= n else pairs


def all_signal_sessions(
    trading_dates: list[date],
    anchor: date,
) -> list[tuple[date, date]]:
    """All (signal_date, exit_date) pairs with signal_date <= anchor, oldest first."""
    sd = sorted({d for d in trading_dates if d <= anchor})
    if len(sd) < 2:
        return []
    return [(sd[i], sd[i + 1]) for i in range(len(sd) - 1)]


def filter_signal_sessions_by_min_pool(
    pairs: list[tuple[date, date]],
    session_buckets: dict[date, list[Any]],
    min_pool_tickers: int,
) -> list[tuple[date, date]]:
    """Keep sessions whose pool has at least min_pool_tickers rows."""
    return [
        (sig, exit_d)
        for sig, exit_d in pairs
        if len(session_buckets.get(sig, [])) >= min_pool_tickers
    ]


def _close_on_session(df: pd.DataFrame, session: date) -> float | None:
    idx_list = df.index[df["nyd"] == session].tolist()
    if not idx_list:
        return None
    return float(df.loc[int(idx_list[0]), "Close"])


def portfolio_return_distance_band(
    results: list[Ema9ScreenResult],
    lo: float = -1.0,
    hi: float = 1.0,
) -> tuple[float | None, int]:
    """Equal-weight return for prior-table rows in [lo, hi] on pct_from_ema_bar_low."""
    return mean_return_in_distance_band(results, lo, hi)


def distance_band_return_matrix_observations(
    observations: list[EmaDistanceObservation],
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> pd.DataFrame:
    """Same layout as distance_band_return_matrix for backtest observations."""
    row_vals = list(grid)
    col_vals = list(reversed(grid))
    rows_out: list[list[float]] = []
    for lo in row_vals:
        row: list[float] = []
        for hi in col_vals:
            if lo >= hi:
                row.append(float("nan"))
                continue
            mean, _ = mean_return_for_observations(observations, lo, hi)
            row.append(mean if mean is not None else float("nan"))
        rows_out.append(row)
    idx = [f"{x:g}" for x in row_vals]
    cols = [f"{x:g}" for x in col_vals]
    return pd.DataFrame(rows_out, index=idx, columns=cols)


def best_distance_band_for_observations(
    observations: list[EmaDistanceObservation],
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> BandReturnSummary | None:
    best: BandReturnSummary | None = None
    best_width = -1.0
    for lo, hi in iter_distance_bands(grid):
        mean, n = mean_return_for_observations(observations, lo, hi)
        if mean is None:
            continue
        width = hi - lo
        if best is None:
            best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
            best_width = width
            continue
        if mean > best.mean_return_pct + 1e-9:
            best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
            best_width = width
        elif abs(mean - best.mean_return_pct) <= 1e-9:
            if n > best.n or (n == best.n and width > best_width):
                best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
                best_width = width
    return best


def backtest_distance_band_pool(
    rows: list[TickerAnalysisRow],
    *,
    report_date: date | None = None,
    n_sessions: int | None = 5,
    min_pool_tickers: int = BACKTEST_MIN_POOL_TICKERS,
    pool_lo: float = -2.0,
    pool_hi: float = 2.0,
    delay_s: float = 0.25,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> EmaDistanceBacktestResult:
    """
    Yahoo-only backtest over signal days (per ticker).

    When n_sessions is set: use the last n_sessions signal days on the reference calendar.
    When n_sessions is None: include every available session (reference calendar) where the
    pool has at least min_pool_tickers tickers.

    Pool: spreadsheet tickers where pct_from_ema_bar_low is in [pool_lo, pool_hi]
    on that signal day (no near-EMA / rising-EMA filter).
    Return: buy signal-day close, sell next-session close.
    """
    report_date = report_date or today_ny()
    max_history = n_sessions is None
    canonical_pairs: list[tuple[date, date]] = []
    session_buckets: dict[date, list[Ema9ScreenResult]] = {}
    total = len(rows)

    for i, row in enumerate(rows, start=1):
        if on_progress:
            on_progress(row.ticker, i, total)

        sym = yahoo_ticker(row.ticker)
        if not sym:
            continue

        t = yf.Ticker(sym)
        df = yahoo_daily_ohlcv(t)
        if df is None or df.empty:
            if delay_s > 0 and i < total:
                time.sleep(delay_s)
            continue

        anchor, _ = resolve_anchor_trade_date(df["nyd"].tolist(), report_date)
        if anchor is None:
            if delay_s > 0 and i < total:
                time.sleep(delay_s)
            continue

        if not canonical_pairs:
            if max_history:
                canonical_pairs = all_signal_sessions(df["nyd"].tolist(), anchor)
            else:
                canonical_pairs = last_n_signal_sessions(
                    df["nyd"].tolist(), anchor, n_sessions or 5
                )
            session_buckets = {sig: [] for sig, _ in canonical_pairs}

        if max_history:
            pairs = all_signal_sessions(df["nyd"].tolist(), anchor)
        else:
            pairs = last_n_signal_sessions(df["nyd"].tolist(), anchor, n_sessions or 5)
        status = _status_from_row(row)
        entry_setup = _entry_setup_from_row(row)

        for sig, exit_d in pairs:
            if sig not in session_buckets:
                continue
            out = _screen_df_at_session(
                df,
                sym,
                status=status,
                entry_setup=entry_setup,
                session_date=sig,
                max_pct_from_ema=100.0,
            )
            if isinstance(out, Ema9Skip):
                continue
            if not (pool_lo <= out.pct_from_ema <= pool_hi):
                continue
            entry_close = _close_on_session(df, sig)
            exit_close = _close_on_session(df, exit_d)
            ret = forward_return_pct(
                entry_close or 0.0,
                exit_close or 0.0,
            )
            if ret is None:
                continue
            session_buckets[sig].append(replace(out, forward_return_pct=ret))

        if delay_s > 0 and i < total:
            time.sleep(delay_s)

    if max_history:
        canonical_pairs = filter_signal_sessions_by_min_pool(
            canonical_pairs, session_buckets, min_pool_tickers
        )

    session_days: list[EmaDistanceSessionDay] = []
    for sig, exit_d in canonical_pairs:
        pool = session_buckets.get(sig, [])
        session_days.append(
            EmaDistanceSessionDay(
                signal_date=sig,
                exit_date=exit_d,
                pool_results=pool,
                best_band=best_distance_band_on_grid(pool),
                matrix=distance_band_return_matrix(pool),
            )
        )

    return EmaDistanceBacktestResult(
        session_days=session_days,
        n_tickers=total,
        n_sessions_requested=n_sessions,
        min_pool_tickers=min_pool_tickers if max_history else None,
    )


def distance_band_return_matrix(
    results: list[Ema9ScreenResult],
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> pd.DataFrame:
    """
    Matrix of equal-weight mean returns_pct by distance band [row, column].

    Rows: grid low bound (−2 … +2, step 0.5). Columns: grid high bound (+2 … −2).
    Cell is mean return when row < column; NaN when row >= column (incl. row == column).
    """
    row_vals = list(grid)
    col_vals = list(reversed(grid))
    rows_out: list[list[float]] = []
    for lo in row_vals:
        row: list[float] = []
        for hi in col_vals:
            if lo >= hi:
                row.append(float("nan"))
                continue
            mean, _ = mean_return_in_distance_band(results, lo, hi)
            row.append(mean if mean is not None else float("nan"))
        rows_out.append(row)
    idx = [f"{x:g}" for x in row_vals]
    cols = [f"{x:g}" for x in col_vals]
    return pd.DataFrame(rows_out, index=idx, columns=cols)


def format_distance_band_matrix_display(matrix: pd.DataFrame) -> pd.DataFrame:
    """String matrix for UI: percentages or NA."""

    def _fmt(v: object) -> str:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return "NA"
        try:
            return f"{float(v):.2f}%"
        except (TypeError, ValueError):
            return "NA"

    return matrix.map(_fmt)


_BAND_RET_LIGHT_GREEN_BG = "#d4edda"
_BAND_RET_LIGHT_GREEN_FG = "#155724"
_BAND_RET_GREEN_BG = "#28a745"
_BAND_RET_GREEN_FG = "#ffffff"
_BAND_RET_LIGHT_RED_BG = "#f8d7da"
_BAND_RET_LIGHT_RED_FG = "#721c24"
_BAND_RET_RED_BG = "#dc3545"
_BAND_RET_RED_FG = "#ffffff"
_BAND_RET_NA_FG = "#6c757d"
_BAND_COL_BEST_BORDER = "#198754"
_BAND_COL_WORST_BORDER = "#dc3545"
_BAND_COL_BORDER_WIDTH = "3px"


def distance_band_return_matrix_column_extremes(
    matrix: pd.DataFrame,
) -> tuple[str | None, str | None]:
    """Return (highest-mean column, lowest-mean column); ties pick first column."""
    avgs: list[tuple[str, float]] = []
    for col in matrix.columns:
        vals = matrix[col].dropna()
        if len(vals) == 0:
            continue
        avgs.append((str(col), float(vals.mean())))
    if len(avgs) < 2:
        return None, None
    best_col, best_avg = max(avgs, key=lambda item: item[1])
    worst_col, worst_avg = min(avgs, key=lambda item: item[1])
    if best_col == worst_col or abs(best_avg - worst_avg) < 1e-9:
        return None, None
    return best_col, worst_col


def _distance_band_return_column_border_css(
    *,
    col: str,
    row_pos: int,
    n_rows: int,
    best_col: str | None,
    worst_col: str | None,
) -> str:
    if col == best_col:
        color = _BAND_COL_BEST_BORDER
    elif col == worst_col:
        color = _BAND_COL_WORST_BORDER
    else:
        return ""
    width = _BAND_COL_BORDER_WIDTH
    parts = [
        f"border-left: {width} solid {color}",
        f"border-right: {width} solid {color}",
    ]
    if row_pos == 0:
        parts.append(f"border-top: {width} solid {color}")
    if row_pos == n_rows - 1:
        parts.append(f"border-bottom: {width} solid {color}")
    return "; ".join(parts) + ";"


def distance_band_return_cell_css(v: object) -> str:
    """CSS for one matrix cell from its numeric return (pct); NA stays unshaded."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return f"color: {_BAND_RET_NA_FG};"
    try:
        pct = float(v)
    except (TypeError, ValueError):
        return f"color: {_BAND_RET_NA_FG};"
    if pct > 4.0:
        return (
            f"background-color: {_BAND_RET_GREEN_BG}; color: {_BAND_RET_GREEN_FG};"
        )
    if pct >= 0.0:
        return (
            f"background-color: {_BAND_RET_LIGHT_GREEN_BG}; "
            f"color: {_BAND_RET_LIGHT_GREEN_FG};"
        )
    if pct >= -2.5:
        return (
            f"background-color: {_BAND_RET_LIGHT_RED_BG}; "
            f"color: {_BAND_RET_LIGHT_RED_FG};"
        )
    return f"background-color: {_BAND_RET_RED_BG}; color: {_BAND_RET_RED_FG};"


def style_distance_band_return_matrix(matrix: pd.DataFrame) -> pd.io.formats.style.Styler:
    """Formatted matrix with return-based background colors for Streamlit display."""
    display = format_distance_band_matrix_display(matrix)
    best_col, worst_col = distance_band_return_matrix_column_extremes(matrix)
    n_rows = len(matrix.index)

    def _row_styles(row: pd.Series) -> list[str]:
        idx = row.name
        row_pos = matrix.index.get_loc(idx)
        styles: list[str] = []
        for col in row.index:
            css = distance_band_return_cell_css(matrix.loc[idx, col])
            border = _distance_band_return_column_border_css(
                col=str(col),
                row_pos=int(row_pos),
                n_rows=n_rows,
                best_col=best_col,
                worst_col=worst_col,
            )
            if border:
                css = f"{css} {border}"
            styles.append(css)
        return styles

    return display.style.apply(_row_styles, axis=1)


def best_distance_band_on_grid(
    results: list[Ema9ScreenResult],
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> BandReturnSummary | None:
    """
    Band on grid maximizing equal-weight mean return (prior-table rows only).
    Tie-break: higher n, then wider (hi - lo).
    """
    best: BandReturnSummary | None = None
    best_width = -1.0
    for lo, hi in iter_distance_bands(grid):
        mean, n = mean_return_in_distance_band(results, lo, hi)
        if mean is None:
            continue
        width = hi - lo
        if best is None:
            best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
            best_width = width
            continue
        if mean > best.mean_return_pct + 1e-9:
            best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
            best_width = width
        elif abs(mean - best.mean_return_pct) <= 1e-9:
            if n > best.n or (n == best.n and width > best_width):
                best = BandReturnSummary(lo=lo, hi=hi, mean_return_pct=mean, n=n)
                best_width = width
    return best


def format_band_partition(lo: float, hi: float) -> str:
    """Display label for an EMA distance band on the grid."""
    return f"[{lo:g}%, {hi:g}%]"


BACKTEST_PARTITION_COL = "Partition (EMA range)"
BACKTEST_BEST_BAND_WIN_COUNT_COL = "Number of times highest returns recorded for this range"


def backtest_best_band_win_summary(
    result: EmaDistanceBacktestResult,
    grid: tuple[float, ...] = BAND_GRID_PCT,
) -> pd.DataFrame:
    """
    For each grid band, count sessions where that band had the highest mean return.

    Uses the same best-band logic as per-session matrices (tie-break: higher n, wider band).
    """
    counts: dict[tuple[float, float], int] = {
        (lo, hi): 0 for lo, hi in iter_distance_bands(grid)
    }
    for day in result.session_days:
        if day.best_band is None:
            continue
        key = (day.best_band.lo, day.best_band.hi)
        counts[key] = counts.get(key, 0) + 1

    rows = [
        {
            BACKTEST_PARTITION_COL: format_band_partition(lo, hi),
            BACKTEST_BEST_BAND_WIN_COUNT_COL: counts[(lo, hi)],
        }
        for lo, hi in iter_distance_bands(grid)
    ]
    return (
        pd.DataFrame(rows)
        .sort_values(BACKTEST_BEST_BAND_WIN_COUNT_COL, ascending=False)
        .reset_index(drop=True)
    )


def scan_ticker_analysis_ema9_dual(
    rows: list[TickerAnalysisRow],
    *,
    report_date: date | None = None,
    max_pct_from_ema: float = 2.0,
    delay_s: float = 0.25,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> Ema9DualScanOutput:
    """Scan all sheet rows for current and prior session (one Yahoo fetch per ticker)."""
    cfg = ticker_analysis_config()
    min_spike_pct = float(cfg.get("spike_min_pct") or 10.0)
    swing_lost_min_above = float(cfg.get("swing_lost_min_above_pre_spike_pct") or 8.0)

    current_matches: list[Ema9ScreenResult] = []
    current_skipped: list[Ema9Skip] = []
    prior_matches: list[Ema9ScreenResult] = []
    prior_skipped: list[Ema9Skip] = []
    excluded_swing_lost: list[Ema9Skip] = []
    total = len(rows)
    report_date = report_date or today_ny()

    for i, row in enumerate(rows, start=1):
        status = _status_from_row(row)
        entry_setup = _entry_setup_from_row(row)
        if on_progress:
            on_progress(row.ticker, i, total)

        sym = yahoo_ticker(row.ticker)
        if not sym:
            skip = Ema9Skip(
                ticker=row.ticker,
                status=status,
                reason="invalid_symbol",
                entry_setup=entry_setup,
            )
            current_skipped.append(skip)
            prior_skipped.append(skip)
            continue

        t = yf.Ticker(sym)
        df = yahoo_daily_ohlcv(t)
        if df is None or df.empty:
            skip = Ema9Skip(
                ticker=sym, status=status, reason="no_bars", entry_setup=entry_setup
            )
            current_skipped.append(skip)
            prior_skipped.append(skip)
            if delay_s > 0 and i < total:
                time.sleep(delay_s)
            continue

        current_sess, _ = resolve_session_pair(df["nyd"].tolist(), report_date)
        if current_sess is not None:
            spike = resolve_spike_for_row(row, df, min_pct=min_spike_pct)
            if spike is not None and is_swing_lost_at_anchor(
                df,
                spike,
                current_sess,
                min_above_pre_spike_pct=swing_lost_min_above,
            ):
                excluded_swing_lost.append(
                    Ema9Skip(
                        ticker=sym,
                        status=status,
                        reason="swing_lost",
                        entry_setup=entry_setup,
                    )
                )
                if delay_s > 0 and i < total:
                    time.sleep(delay_s)
                continue

        cur, prior = screen_ticker_ema9_dual(
            row.ticker,
            status=status,
            entry_setup=entry_setup,
            report_date=report_date,
            max_pct_from_ema=max_pct_from_ema,
            df=df,
        )
        _collect_match(cur, current_matches, current_skipped)
        _collect_prior_match(cur, prior, prior_matches, prior_skipped)
        if delay_s > 0 and i < total:
            time.sleep(delay_s)

    return Ema9DualScanOutput(
        current_matches=current_matches,
        current_skipped=current_skipped,
        prior_matches=prior_matches,
        prior_skipped=prior_skipped,
        excluded_swing_lost=excluded_swing_lost,
    )


def scan_ticker_analysis_ema9(
    rows: list[TickerAnalysisRow],
    *,
    report_date: date | None = None,
    max_pct_from_ema: float = 2.0,
    delay_s: float = 0.25,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> tuple[list[Ema9ScreenResult], list[Ema9Skip]]:
    """Scan current session only (backward compatible)."""
    out = scan_ticker_analysis_ema9_dual(
        rows,
        report_date=report_date,
        max_pct_from_ema=max_pct_from_ema,
        delay_s=delay_s,
        on_progress=on_progress,
    )
    return out.current_matches, out.current_skipped


def results_to_records(
    results: list[Ema9ScreenResult],
    *,
    include_returns: bool = False,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for r in results:
        row: dict[str, Any] = {
            "ticker": r.ticker,
            "status": r.status,
            "entry_setup": r.entry_setup,
            "session_date": r.session_date.isoformat(),
            "open": round(r.open, 4),
            "high": round(r.high, 4),
            "low": round(r.low, 4),
            "close": round(r.close, 4),
            "bar_low": round(r.bar_low, 4),
            "bar_high": round(r.bar_high, 4),
            "ema9": round(r.ema9, 4),
            "pct_from_ema_bar_low": round(r.pct_from_ema, 3),
            "near_ema": r.near_ema,
            "ema_within_bar": r.ema_between_oc,
            "rising_ema": r.rising_ema,
            "ema9_prev1": round(r.ema9_d1, 4),
            "ema9_prev2": round(r.ema9_d2, 4),
            "ema9_prev3": round(r.ema9_d3, 4),
        }
        if include_returns:
            row["returns_pct"] = (
                round(r.forward_return_pct, 3)
                if r.forward_return_pct is not None
                else None
            )
        records.append(row)
    return records


def describe_session_pair(report_date: date, trading_dates: list[date] | None = None) -> str:
    """Human-readable label for UI captions (uses a reference date list if provided)."""
    if trading_dates:
        current, prior = resolve_session_pair(trading_dates, report_date)
    else:
        current, prior = None, None
    if current is None:
        return f"No session on or before {report_date}"
    if prior is None:
        return f"Current session {current}; no prior session in data"
    return f"Current session {current}; prior session {prior}"


__all__ = [
    "BAND_GRID_PCT",
    "BACKTEST_MIN_POOL_TICKERS",
    "BACKTEST_SESSION_COUNTS",
    "BandReturnSummary",
    "EmaDistanceBacktestResult",
    "EmaDistanceObservation",
    "EmaDistanceSessionDay",
    "Ema9DualScanOutput",
    "Ema9ScreenResult",
    "Ema9Skip",
    "_bar_high",
    "_bar_low",
    "_ema_within_bar",
    "_pct_distance",
    "all_signal_sessions",
    "backtest_best_band_win_summary",
    "BACKTEST_BEST_BAND_WIN_COUNT_COL",
    "BACKTEST_PARTITION_COL",
    "format_band_partition",
    "best_distance_band_for_observations",
    "best_distance_band_on_grid",
    "distance_band_return_matrix",
    "distance_band_return_matrix_observations",
    "describe_session_pair",
    "filter_signal_sessions_by_min_pool",
    "style_distance_band_return_matrix",
    "distance_band_return_cell_css",
    "distance_band_return_matrix_column_extremes",
    "ema9_on_closes",
    "forward_return_pct",
    "iter_distance_bands",
    "last_n_signal_sessions",
    "mean_return_for_observations",
    "mean_return_in_distance_band",
    "portfolio_return_distance_band",
    "resolve_session_pair",
    "results_to_records",
    "scan_ticker_analysis_ema9",
    "scan_ticker_analysis_ema9_dual",
    "screen_ticker_ema9",
    "screen_ticker_ema9_dual",
    "today_ny",
]
