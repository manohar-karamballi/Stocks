"""Unit tests for 9-day EMA screener logic."""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.analysis.ema9_screener import (
    Ema9ScreenResult,
    _bar_low,
    _ema_within_bar,
    _pct_distance,
    _rising_ema_at,
    best_distance_band_on_grid,
    distance_band_return_matrix,
    EmaDistanceBacktestResult,
    EmaDistanceObservation,
    EmaDistanceSessionDay,
    BandReturnSummary,
    backtest_best_band_win_summary,
    ema9_on_closes,
    last_n_signal_sessions,
    all_signal_sessions,
    filter_signal_sessions_by_min_pool,
    mean_return_for_observations,
    best_distance_band_for_observations,
    distance_band_return_cell_css,
    distance_band_return_matrix_column_extremes,
    forward_return_pct,
    iter_distance_bands,
    portfolio_return_distance_band,
    resolve_session_pair,
    style_distance_band_return_matrix,
)
from dataclasses import replace


def test_bar_low_is_min_oclh() -> None:
    assert _bar_low(10.0, 13.0, 9.5, 12.0) == 9.5
    assert _bar_low(12.0, 13.0, 11.0, 10.0) == 10.0


def test_ema_within_bar() -> None:
    assert _ema_within_bar(10.0, 13.0, 9.0, 12.0, 11.0) is True
    assert _ema_within_bar(10.0, 13.0, 9.0, 12.0, 9.5) is True
    assert _ema_within_bar(10.0, 12.0, 10.5, 11.0, 9.0) is False
    assert _ema_within_bar(10.0, 12.0, 10.5, 11.0, 13.0) is False
    # EMA inside open-close body but outside full bar if wick extends — use wicks
    assert _ema_within_bar(10.0, 15.0, 8.0, 12.0, 9.5) is True
    assert _ema_within_bar(10.0, 12.0, 10.5, 11.0, 12.5) is False  # above bar_high (12)


def test_pct_distance_from_bar_low() -> None:
    ema = 100.0
    bar_low = 99.0
    assert abs(_pct_distance(bar_low, ema)) == 1.0
    close_far = 110.0
    assert abs(_pct_distance(close_far, ema)) == 10.0
    assert abs(_pct_distance(bar_low, ema)) <= 2.0


def test_rising_ema_at() -> None:
    ema = pd.Series([1.0, 1.1, 1.2, 1.3, 1.5])
    assert _rising_ema_at(ema, 4) is True
    ema_flat = pd.Series([1.0, 1.1, 1.2, 1.15, 1.5])
    assert _rising_ema_at(ema_flat, 3) is False  # 1.15 < 1.2
    assert _rising_ema_at(ema, 2) is False


def test_resolve_session_pair() -> None:
    dates = [date(2026, 5, 20), date(2026, 5, 21), date(2026, 5, 22), date(2026, 5, 27)]
    cur, prior = resolve_session_pair(dates, date(2026, 5, 27))
    assert cur == date(2026, 5, 27)
    assert prior == date(2026, 5, 22)
    cur2, prior2 = resolve_session_pair(dates, date(2026, 5, 26))
    assert cur2 == date(2026, 5, 22)
    assert prior2 == date(2026, 5, 21)


def test_ema9_monotonic_increasing_closes() -> None:
    closes = pd.Series([float(i) for i in range(1, 20)])
    ema = ema9_on_closes(closes)
    idx = len(closes) - 1
    assert float(ema.iloc[idx]) > float(ema.iloc[idx - 1]) > float(ema.iloc[idx - 2]) > float(
        ema.iloc[idx - 3]
    )


def test_forward_return_pct() -> None:
    assert forward_return_pct(100.0, 110.0) == 10.0
    assert forward_return_pct(100.0, 90.0) == -10.0
    assert forward_return_pct(0.0, 100.0) is None


def _sample_prior_row(
    ticker: str,
    pct_from_ema: float,
    forward_return_pct: float | None,
) -> Ema9ScreenResult:
    base = Ema9ScreenResult(
        ticker=ticker,
        status="WAIT_IN_RANGE",
        entry_setup="",
        session_date=date(2026, 5, 26),
        open=10.0,
        high=11.0,
        low=9.5,
        close=10.5,
        bar_low=9.5,
        bar_high=11.0,
        ema9=10.0,
        pct_from_ema=pct_from_ema,
        near_ema=True,
        ema_between_oc=False,
        rising_ema=True,
        ema9_d1=9.8,
        ema9_d2=9.6,
        ema9_d3=9.4,
    )
    return replace(base, forward_return_pct=forward_return_pct)


def test_portfolio_return_distance_band() -> None:
    rows = [
        _sample_prior_row("A", -0.5, 10.0),
        _sample_prior_row("B", 0.8, 4.0),
        _sample_prior_row("C", 2.0, 100.0),
    ]
    mean, n = portfolio_return_distance_band(rows, lo=-1.0, hi=1.0)
    assert n == 2
    assert mean == 7.0


def test_best_distance_band_on_grid() -> None:
    rows = [
        _sample_prior_row("A", -1.8, 20.0),
        _sample_prior_row("B", -1.7, 18.0),
        _sample_prior_row("C", 0.0, 2.0),
        _sample_prior_row("D", 0.1, 2.0),
    ]
    best = best_distance_band_on_grid(rows)
    assert best is not None
    assert best.lo == -2.0
    # Mean 19% for [-2,-1.5] and [-2,-0.5]; tie-break prefers wider band.
    assert best.hi == -0.5
    assert best.mean_return_pct == 19.0
    assert best.n == 2


def test_iter_distance_bands_count() -> None:
    assert len(list(iter_distance_bands())) == 45


def test_last_n_signal_sessions() -> None:
    dates = [
        date(2026, 5, 20),
        date(2026, 5, 21),
        date(2026, 5, 22),
        date(2026, 5, 23),
        date(2026, 5, 26),
        date(2026, 5, 27),
    ]
    pairs = last_n_signal_sessions(dates, date(2026, 5, 27), n=5)
    assert len(pairs) == 5
    assert pairs[-1] == (date(2026, 5, 26), date(2026, 5, 27))
    assert len(last_n_signal_sessions(dates, date(2026, 5, 27), n=10)) == 5
    all_pairs = all_signal_sessions(dates, date(2026, 5, 27))
    assert len(all_pairs) == 5
    assert all_pairs[0] == (date(2026, 5, 20), date(2026, 5, 21))


def test_filter_signal_sessions_by_min_pool() -> None:
    pairs = [
        (date(2026, 5, 20), date(2026, 5, 21)),
        (date(2026, 5, 21), date(2026, 5, 22)),
        (date(2026, 5, 22), date(2026, 5, 23)),
    ]
    buckets = {
        date(2026, 5, 20): [1] * 12,
        date(2026, 5, 21): [1] * 8,
        date(2026, 5, 22): [1] * 10,
    }
    out = filter_signal_sessions_by_min_pool(pairs, buckets, 10)
    assert out == [
        (date(2026, 5, 20), date(2026, 5, 21)),
        (date(2026, 5, 22), date(2026, 5, 23)),
    ]


def test_mean_return_for_observations() -> None:
    obs = [
        EmaDistanceObservation("A", date(2026, 5, 26), date(2026, 5, 27), -0.5, 10.0),
        EmaDistanceObservation("B", date(2026, 5, 26), date(2026, 5, 27), 1.5, 4.0),
    ]
    mean, n = mean_return_for_observations(obs, -1.0, 1.0)
    assert n == 1
    assert mean == 10.0
    best = best_distance_band_for_observations(obs)
    assert best is not None
    assert best.n >= 1


def test_distance_band_return_matrix() -> None:
    rows = [
        _sample_prior_row("A", -0.5, 10.0),
        _sample_prior_row("B", 0.5, 6.0),
    ]
    mat = distance_band_return_matrix(rows)
    assert mat.shape == (9, 9)
    assert mat.index[0] == "-2"
    assert mat.columns[0] == "2"
    assert mat.loc["-2", "2"] == 8.0
    assert pd.isna(mat.loc["0", "0"])
    assert pd.isna(mat.loc["2", "-2"])


def test_distance_band_return_cell_css_bands() -> None:
    assert "d4edda" in distance_band_return_cell_css(0.0)
    assert "d4edda" in distance_band_return_cell_css(4.0)
    assert "28a745" in distance_band_return_cell_css(4.01)
    assert "f8d7da" in distance_band_return_cell_css(-2.5)
    assert "f8d7da" in distance_band_return_cell_css(-0.01)
    assert "dc3545" in distance_band_return_cell_css(-2.51)
    assert "6c757d" in distance_band_return_cell_css(float("nan"))


def test_distance_band_return_matrix_column_extremes() -> None:
    mat = pd.DataFrame(
        {
            "2": [10.0, 8.0, float("nan")],
            "1": [6.0, float("nan"), float("nan")],
            "0": [float("nan"), float("nan"), float("nan")],
        },
        index=["-1", "0", "1"],
    )
    best, worst = distance_band_return_matrix_column_extremes(mat)
    assert best == "2"
    assert worst == "1"

    flat = pd.DataFrame({"a": [1.0, 2.0], "b": [1.5, 1.5]}, index=["r0", "r1"])
    assert distance_band_return_matrix_column_extremes(flat) == (None, None)

    spread = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]}, index=["r0", "r1"])
    assert distance_band_return_matrix_column_extremes(spread) == ("b", "a")


def test_style_distance_band_return_matrix() -> None:
    rows = [
        _sample_prior_row("A", -0.5, 10.0),
        _sample_prior_row("B", 0.5, 6.0),
    ]
    mat = distance_band_return_matrix(rows)
    styled = style_distance_band_return_matrix(mat)
    assert styled.data.loc["-2", "2"] == "8.00%"
    ctx = styled._compute().ctx  # noqa: SLF001
    assert any("background-color" in prop for props in ctx.values() for prop, _ in props)
    best, worst = distance_band_return_matrix_column_extremes(mat)
    assert best is not None and worst is not None
    best_styles = [ctx[(ri, ci)] for ri, col in enumerate(mat.columns) if col == best for ci in [mat.columns.get_loc(col)]]
    worst_styles = [ctx[(ri, ci)] for ri, col in enumerate(mat.columns) if col == worst for ci in [mat.columns.get_loc(col)]]
    assert any("border-left" in prop and "198754" in val for styles in best_styles for prop, val in styles)
    assert any("border-left" in prop and "dc3545" in val for styles in worst_styles for prop, val in styles)


def _sample_session_day(
    signal: date,
    *,
    best_lo: float,
    best_hi: float,
) -> EmaDistanceSessionDay:
    return EmaDistanceSessionDay(
        signal_date=signal,
        exit_date=signal,
        pool_results=[],
        best_band=BandReturnSummary(
            lo=best_lo,
            hi=best_hi,
            mean_return_pct=5.0,
            n=3,
        ),
        matrix=pd.DataFrame(),
    )


def test_backtest_best_band_win_summary() -> None:
    bt = EmaDistanceBacktestResult(
        session_days=[
            _sample_session_day(date(2026, 5, 20), best_lo=-1.0, best_hi=1.0),
            _sample_session_day(date(2026, 5, 21), best_lo=-1.0, best_hi=1.0),
            _sample_session_day(date(2026, 5, 22), best_lo=-0.5, best_hi=0.5),
        ],
        n_tickers=10,
        n_sessions_requested=3,
    )
    summary = backtest_best_band_win_summary(bt)
    top = summary.iloc[0]
    assert top["Partition (EMA range)"] == "[-1%, 1%]"
    assert top["Number of times highest returns recorded for this range"] == 2
    row_half = summary.loc[
        summary["Partition (EMA range)"] == "[-0.5%, 0.5%]",
        "Number of times highest returns recorded for this range",
    ].iloc[0]
    assert row_half == 1
    assert summary["Number of times highest returns recorded for this range"].sum() == 3
