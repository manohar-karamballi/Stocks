"""Tests for spike anchoring and programmatic delayed EP entry."""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.analysis.ticker_analysis import (
    STATUS_SWING_LOST,
    DelayedEpEval,
    SpikeInfo,
    eval_delayed_ep_entry,
    find_last_spike,
    find_trailing_base,
    resolve_spike_for_row,
    spike_info_from_sheet,
)
from src.analysis.ticker_analysis_sheet import (
    COL_SPIKE_CLOSE,
    COL_SPIKE_DATE,
    COL_SPIKE_OPEN,
    COL_SPIKE_PCT,
    TickerAnalysisRow,
)


def _make_df(bars: list[tuple[date, float, float, float, float, float]]) -> pd.DataFrame:
    """(date, open, high, low, close, volume)."""
    rows = []
    for d, o, h, lo, c, v in bars:
        rows.append({"nyd": pd.Timestamp(d), "Open": o, "High": h, "Low": lo, "Close": c, "Volume": v})
    return pd.DataFrame(rows)


def _spike(
    spike_date: date,
    *,
    pct: float = 15.0,
    pre: float = 100.0,
    close: float = 115.0,
    peak: float = 120.0,
    vol: float = 1_000_000.0,
) -> SpikeInfo:
    return SpikeInfo(
        spike_date=spike_date,
        spike_pct=pct,
        open_price=close - 2.0,
        close_price=close,
        pre_spike_close=pre,
        peak_price=peak,
        spike_volume=vol,
    )


def test_resolve_spike_uses_anchored_date_not_newer_spike() -> None:
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    d2 = date(2024, 1, 4)
    d3 = date(2024, 1, 5)
    df = _make_df(
        [
            (d0, 100, 101, 99, 100, 500_000),
            (d1, 101, 120, 100, 115, 1_000_000),  # +15% spike
            (d2, 114, 116, 113, 115, 400_000),
            (d3, 114, 130, 113, 125, 2_000_000),  # newer +8.7% — not a 10% spike
        ]
    )
    row = TickerAnalysisRow(
        row_index=2,
        ticker="AAA",
        values={COL_SPIKE_DATE: d1, COL_SPIKE_CLOSE: 115.0},
    )
    spike = resolve_spike_for_row(row, df, min_pct=10.0)
    assert spike is not None
    assert spike.spike_date == d1
    assert spike.close_price == 115.0

    newer = find_last_spike(df, 10.0)
    assert newer is not None
    assert newer.spike_date == d1


def test_resolve_spike_does_not_fallback_to_find_last_when_anchored() -> None:
    d0 = date(2024, 2, 1)
    d1 = date(2024, 2, 2)
    d2 = date(2024, 2, 5)
    df = _make_df(
        [
            (d0, 100, 101, 99, 100, 500_000),
            (d1, 101, 120, 100, 115, 1_000_000),
            (d2, 114, 135, 113, 130, 2_000_000),  # +13% newer spike
        ]
    )
    row = TickerAnalysisRow(
        row_index=2,
        ticker="BBB",
        values={
            COL_SPIKE_DATE: d1,
            COL_SPIKE_CLOSE: 115.0,
            COL_SPIKE_OPEN: 101.0,
            COL_SPIKE_PCT: 15.0,
        },
    )
    spike = resolve_spike_for_row(row, df, min_pct=10.0)
    assert spike is not None
    assert spike.spike_date == d1
    assert spike.peak_price == 120.0


def test_spike_info_from_sheet_when_yahoo_bar_missing() -> None:
    d1 = date(2024, 3, 1)
    row = TickerAnalysisRow(
        row_index=2,
        ticker="CCC",
        values={
            COL_SPIKE_DATE: d1,
            COL_SPIKE_CLOSE: 110.0,
            COL_SPIKE_OPEN: 105.0,
            COL_SPIKE_PCT: 10.0,
        },
    )
    df = _make_df([])  # no bars
    assert spike_info_from_sheet(row, df, d1) is None


def test_find_trailing_base_uses_preceding_candle_high() -> None:
    d_spike = date(2024, 4, 1)
    d_pre = date(2024, 4, 2)
    d_b1 = date(2024, 4, 3)
    d_b2 = date(2024, 4, 4)
    d_anchor = date(2024, 4, 5)
    df = _make_df(
        [
            (date(2024, 3, 29), 100, 101, 99, 100, 500_000),
            (d_spike, 101, 120, 100, 115, 1_000_000),
            (d_pre, 105, 108, 104, 106, 600_000),  # base_high = 108
            (d_b1, 106, 107, 105, 106.5, 200_000),
            (d_b2, 106, 107, 105, 106.0, 180_000),
            (d_anchor, 109, 110, 108, 109.0, 150_000),
        ]
    )
    base = find_trailing_base(
        df, d_anchor, spike_date=d_spike, pct_band=3.0, min_sessions=2
    )
    assert base is not None
    assert base.base_high == 108.0
    assert base.num_sessions == 2
    assert base.base_end == d_b2
    assert base.base_end < d_anchor


def test_eval_delayed_ep_entry_all_conditions_pass() -> None:
    d_spike = date(2024, 5, 1)
    d_pre = date(2024, 5, 2)
    d_b1 = date(2024, 5, 3)
    d_b2 = date(2024, 5, 6)
    d_anchor = date(2024, 5, 7)
    df = _make_df(
        [
            (date(2024, 4, 30), 100, 101, 99, 100, 500_000),
            (d_spike, 101, 120, 100, 115, 1_000_000),
            (d_pre, 102, 105, 101, 103, 600_000),
            (d_b1, 103, 104, 102, 103.0, 250_000),
            (d_b2, 103, 104, 102, 103.2, 240_000),
            (d_anchor, 106, 107, 105, 106.0, 200_000),  # ~11.7% off peak 120
        ]
    )
    spike = _spike(d_spike)
    cfg = {
        "delayed_ep_min_drawdown_pct": 12.0,
        "delayed_ep_max_drawdown_pct": 20.0,
        "delayed_ep_max_volume_ratio": 0.30,
        "delayed_ep_base_pct": 3.0,
        "delayed_ep_base_min_sessions": 2,
    }
    current = 106.0
    result = eval_delayed_ep_entry(df, spike, d_anchor, current, cfg)
    assert isinstance(result, DelayedEpEval)
    # drawdown from 120 = 11.67% — below 12% min, should fail (a)
    assert result.result == "No"
    assert result.swing_lost is False


def test_eval_delayed_ep_entry_passes_with_sufficient_drawdown() -> None:
    d_spike = date(2024, 6, 1)
    d_pre = date(2024, 6, 2)
    d_b1 = date(2024, 6, 3)
    d_b2 = date(2024, 6, 4)
    d_anchor = date(2024, 6, 5)
    df = _make_df(
        [
            (date(2024, 5, 31), 100, 101, 99, 100, 500_000),
            (d_spike, 101, 120, 100, 115, 1_000_000),
            (d_pre, 98, 100, 97, 99, 600_000),  # base_high = 100
            (d_b1, 99, 100, 98, 99.0, 250_000),
            (d_b2, 99, 100, 98, 99.5, 240_000),
            (d_anchor, 101, 102, 100, 101.0, 200_000),  # 15.8% off peak, vol 20%
        ]
    )
    spike = _spike(d_spike)
    cfg = {
        "delayed_ep_min_drawdown_pct": 12.0,
        "delayed_ep_max_drawdown_pct": 20.0,
        "delayed_ep_max_volume_ratio": 0.30,
        "delayed_ep_base_pct": 3.0,
        "delayed_ep_base_min_sessions": 2,
    }
    result = eval_delayed_ep_entry(df, spike, d_anchor, 101.0, cfg)
    assert result.result == "Yes"
    assert result.swing_lost is False


def test_eval_delayed_ep_below_pre_spike_is_swing_lost() -> None:
    d_spike = date(2024, 7, 1)
    d_anchor = date(2024, 7, 5)
    df = _make_df(
        [
            (date(2024, 6, 28), 100, 101, 99, 100, 500_000),
            (d_spike, 101, 120, 100, 115, 1_000_000),
            (date(2024, 7, 2), 95, 96, 94, 95, 300_000),
            (date(2024, 7, 3), 94, 95, 93, 94, 280_000),
            (date(2024, 7, 4), 93, 94, 92, 93, 260_000),
            (d_anchor, 92, 93, 91, 92, 250_000),
        ]
    )
    spike = _spike(d_spike, pre=100.0)
    cfg = {"delayed_ep_min_drawdown_pct": 12.0, "delayed_ep_max_drawdown_pct": 20.0}
    result = eval_delayed_ep_entry(df, spike, d_anchor, 92.0, cfg)
    assert result.result == "No"
    assert result.swing_lost is True


def test_eval_delayed_ep_volume_missing_returns_none() -> None:
    d_spike = date(2024, 8, 1)
    d_anchor = date(2024, 8, 2)
    df = _make_df([(date(2024, 7, 31), 100, 101, 99, 100, 500_000)])
    spike = _spike(d_spike)
    result = eval_delayed_ep_entry(df, spike, d_anchor, 100.0, {})
    assert result.result is None
