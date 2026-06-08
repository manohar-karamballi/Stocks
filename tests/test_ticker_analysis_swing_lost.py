"""Unit tests for swing-lost classification."""

from __future__ import annotations

from src.analysis.ticker_analysis import (
    STATUS_SWING_LOST,
    STATUS_WAIT_SURGING,
    classify_status,
    is_swing_lost,
)


def test_is_swing_lost_requires_spike_pct_drawdown_and_pre_spike_floor() -> None:
    # Spike +15%: pre=100, peak=120. 9% off peak (109) and 9% above pre -> not lost.
    assert is_swing_lost(109.0, 120.0, 100.0, 15.0, min_above_pre_spike_pct=8.0) is False
    # 15% off peak (102) and only 2% above pre -> lost.
    assert is_swing_lost(102.0, 120.0, 100.0, 15.0, min_above_pre_spike_pct=8.0) is True
    # 20% off peak (96) and below pre -> lost.
    assert is_swing_lost(96.0, 120.0, 100.0, 15.0, min_above_pre_spike_pct=8.0) is True


def test_is_swing_lost_false_when_spike_pct_non_positive() -> None:
    assert is_swing_lost(90.0, 120.0, 100.0, 0.0, min_above_pre_spike_pct=8.0) is False


def test_classify_status_swing_lost_uses_spike_pct_not_fixed_20() -> None:
    # Below spike close; 15% spike; 18% off peak from 120 -> 98.4; 98.4 is -1.6% vs pre -> lost.
    status = classify_status(
        98.4,
        spike_close=115.0,
        pre_spike_close=100.0,
        spike_peak=120.0,
        spike_pct=15.0,
        fall_wait_pct=10.0,
        fall_swing_lost_pct=20.0,
        swing_lost_min_above_pre_spike_pct=8.0,
    )
    assert status == STATUS_SWING_LOST


def test_classify_status_wait_surging_above_spike_close() -> None:
    status = classify_status(
        116.0,
        spike_close=115.0,
        pre_spike_close=100.0,
        spike_peak=120.0,
        spike_pct=15.0,
        fall_wait_pct=10.0,
        fall_swing_lost_pct=20.0,
        swing_lost_min_above_pre_spike_pct=8.0,
    )
    assert status == STATUS_WAIT_SURGING
