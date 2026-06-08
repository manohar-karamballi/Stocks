"""
Ticker_Analysis workflow: spike detection, post-spike status, selective VCP/EP via Gemini.

Market data: Yahoo Finance (yfinance). Pattern labels: Gemini (config/gemini.yaml ticker_analysis).
LLM steps gated by status×step matrix; one Gemini call per ticker (config/ticker_analysis_llm_matrix.yaml or UI).
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from collections.abc import Callable
from typing import Any

import pandas as pd
import yfinance as yf

from src.analysis.episodal_pivot import yahoo_daily_ohlcv, yahoo_ticker
from src.analysis.ticker_analysis_llm_matrix import (
    STEPS,
    LlmMatrix,
    LlmStep,
    any_step_enabled_for_status,
    load_matrix,
    matrix_step_enabled,
)
from src.analysis.ticker_analysis_sheet import (
    COL_CURRENT_PRICE,
    COL_EP,
    COL_EP_REASON,
    COL_ENTRY_SETUP,
    COL_PRICE_PCT,
    COL_PRICE_STABILIZED,
    COL_SPIKE_CLOSE,
    COL_SPIKE_DATE,
    COL_SPIKE_OPEN,
    COL_SPIKE_PCT,
    COL_STATUS,
    COL_TICKER,
    COL_VCP,
    COL_VCP_REASON,
    COL_VOL_CONTRACTED,
    DEFAULT_HEADERS,
    TickerAnalysisRow,
    load_ticker_analysis_rows,
    move_rows_to_swing_lost_sheet,
    spike_date_from_row,
    spike_date_is_empty,
    ticker_analysis_config,
    write_row_updates,
)
from src.config_loader import PROJECT_ROOT, get_config, get_prompt_template
from src.gemini_client import generate

logger = logging.getLogger(__name__)

STATUS_WAIT_SURGING = "Wait_SURGING"
STATUS_WAIT_PRICE_FALLING = "Wait_PRICE_FALLING"
STATUS_SWING_LOST = "Swing lost"
STATUS_WAIT_IN_RANGE = "WAIT_IN_RANGE"

_COMBINED_JSON_FIELDS: dict[str, str] = {
    "vcp": "yes_no",
    "vcp_reasoning": "reason",
    "ep": "yes_no",
    "ep_reasoning": "reason",
    "vcp_entry_now": "yes_no",
    "vcp_entry_reasoning": "reason",
    "ep_entry_now": "yes_no",
    "ep_entry_reasoning": "reason",
}


@dataclass
class SpikeInfo:
    spike_date: date
    spike_pct: float
    open_price: float
    close_price: float
    pre_spike_close: float
    peak_price: float
    spike_volume: float


@dataclass
class ProcessResult:
    ticker: str
    updates: dict[str, Any]
    concluded: bool
    run_patterns: bool


@dataclass
class BaseInfo:
    base_start: date
    base_end: date
    base_high: float
    num_sessions: int


@dataclass
class DelayedEpEval:
    result: str | None  # "Yes", "No", or None → LLM fallback
    reasoning: str
    swing_lost: bool
    details: dict[str, Any]


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("%", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fetch_daily(symbol: str, period: str) -> pd.DataFrame | None:
    t = yf.Ticker(yahoo_ticker(symbol))
    return yahoo_daily_ohlcv(t)


def _trading_dates(df: pd.DataFrame) -> list[date]:
    return [pd.Timestamp(d).date() for d in df["nyd"].tolist()]


def find_last_spike(df: pd.DataFrame, min_pct: float) -> SpikeInfo | None:
    """Most recent session where close vs prior close >= min_pct."""
    df = df.sort_values("nyd").reset_index(drop=True)
    threshold = min_pct / 100.0
    best: SpikeInfo | None = None
    for i in range(1, len(df)):
        prev_c = float(df.iloc[i - 1]["Close"])
        if prev_c <= 0:
            continue
        close_d = float(df.iloc[i]["Close"])
        move = (close_d - prev_c) / prev_c
        if move >= threshold:
            d = pd.Timestamp(df.iloc[i]["nyd"]).date()
            best = SpikeInfo(
                spike_date=d,
                spike_pct=round(move * 100.0, 2),
                open_price=float(df.iloc[i]["Open"]),
                close_price=close_d,
                pre_spike_close=prev_c,
                peak_price=float(df.iloc[i]["High"]),
                spike_volume=float(df.iloc[i]["Volume"]),
            )
    return best


def spike_on_date(df: pd.DataFrame, spike_date: date) -> SpikeInfo | None:
    if df is None or df.empty or "nyd" not in df.columns:
        return None
    df = df.sort_values("nyd").reset_index(drop=True)
    dates = _trading_dates(df)
    if spike_date not in dates:
        return None
    idx = dates.index(spike_date)
    if idx < 1:
        return None
    prev_c = float(df.iloc[idx - 1]["Close"])
    close_d = float(df.iloc[idx]["Close"])
    move = (close_d - prev_c) / prev_c if prev_c > 0 else 0.0
    return SpikeInfo(
        spike_date=spike_date,
        spike_pct=round(move * 100.0, 2),
        open_price=float(df.iloc[idx]["Open"]),
        close_price=close_d,
        pre_spike_close=prev_c,
        peak_price=float(df.iloc[idx]["High"]),
        spike_volume=float(df.iloc[idx]["Volume"]),
    )


def business_days_since_spike(df: pd.DataFrame, spike_date: date, as_of: date) -> int:
    dates = [d for d in _trading_dates(df) if spike_date < d <= as_of]
    return len(dates)


def latest_trading_day(df: pd.DataFrame, as_of: date) -> date | None:
    dates = [d for d in _trading_dates(df) if d <= as_of]
    return max(dates) if dates else None


def price_on_date(df: pd.DataFrame, d: date) -> float | None:
    df = df.sort_values("nyd").reset_index(drop=True)
    for _, row in df.iterrows():
        if pd.Timestamp(row["nyd"]).date() == d:
            return float(row["Close"])
    return None


def volume_on_date(df: pd.DataFrame, d: date) -> float | None:
    df = df.sort_values("nyd").reset_index(drop=True)
    for _, row in df.iterrows():
        if pd.Timestamp(row["nyd"]).date() == d:
            return float(row["Volume"])
    return None


def high_on_date(df: pd.DataFrame, d: date) -> float | None:
    df = df.sort_values("nyd").reset_index(drop=True)
    for _, row in df.iterrows():
        if pd.Timestamp(row["nyd"]).date() == d:
            return float(row["High"])
    return None


def pct_vs_pre_spike(current: float, pre_spike_close: float) -> float | None:
    if pre_spike_close <= 0:
        return None
    return round((current - pre_spike_close) / pre_spike_close * 100.0, 2)


def drawdown_vs_spike_close(current: float, spike_close: float) -> float | None:
    if spike_close <= 0:
        return None
    return round((spike_close - current) / spike_close * 100.0, 2)


def drawdown_vs_spike_peak(current: float, spike_peak: float) -> float | None:
    if spike_peak <= 0:
        return None
    return round((spike_peak - current) / spike_peak * 100.0, 2)


def is_swing_lost(
    current: float,
    spike_peak: float,
    pre_spike_close: float,
    spike_pct: float,
    *,
    min_above_pre_spike_pct: float,
) -> bool:
    """
    Swing lost when drawdown from spike-day high >= spike day's % gain (close vs
    prior close) AND current is below min_above_pre_spike_pct above pre-spike close.
    Caller should only invoke when current <= spike close (see classify_status).
    """
    dd_peak = drawdown_vs_spike_peak(current, spike_peak)
    pct_pre = pct_vs_pre_spike(current, pre_spike_close)
    if dd_peak is None or pct_pre is None or spike_pct <= 0:
        return False
    return dd_peak >= spike_pct and pct_pre < min_above_pre_spike_pct


def spike_info_from_sheet(
    row: TickerAnalysisRow,
    df: pd.DataFrame,
    spike_date: date,
) -> SpikeInfo | None:
    """Build SpikeInfo from Yahoo bars and/or sheet columns when date is anchored."""
    spike = spike_on_date(df, spike_date)
    if spike is not None:
        return spike

    close = _to_float(row.values.get(COL_SPIKE_CLOSE))
    open_px = _to_float(row.values.get(COL_SPIKE_OPEN))
    pct = _to_float(row.values.get(COL_SPIKE_PCT))
    if close is None or close <= 0:
        return None

    if df is None or df.empty or "nyd" not in df.columns:
        return None

    df_sorted = df.sort_values("nyd").reset_index(drop=True)
    dates = _trading_dates(df_sorted)
    pre_spike_close = 0.0
    peak_price = max(open_px or close, close)
    spike_volume = 0.0

    if spike_date in dates:
        idx = dates.index(spike_date)
        if idx >= 1:
            pre_spike_close = float(df_sorted.iloc[idx - 1]["Close"])
        peak_price = float(df_sorted.iloc[idx]["High"])
        spike_volume = float(df_sorted.iloc[idx]["Volume"])
        if pct is None and pre_spike_close > 0:
            pct = round((close - pre_spike_close) / pre_spike_close * 100.0, 2)
    elif pct is not None and pct > 0:
        pre_spike_close = close / (1.0 + pct / 100.0)

    if open_px is None:
        open_px = close
    if pct is None:
        pct = 0.0
    if spike_volume <= 0:
        return None
    if pre_spike_close <= 0:
        return None

    return SpikeInfo(
        spike_date=spike_date,
        spike_pct=pct,
        open_price=open_px,
        close_price=close,
        pre_spike_close=pre_spike_close,
        peak_price=peak_price,
        spike_volume=spike_volume,
    )


def resolve_spike_for_row(
    row: TickerAnalysisRow,
    df: pd.DataFrame,
    *,
    min_pct: float = 10.0,
) -> SpikeInfo | None:
    """Resolve spike session for a sheet row using Yahoo daily bars."""
    if spike_date_is_empty(row):
        return find_last_spike(df, min_pct)
    sd = spike_date_from_row(row)
    if sd is None:
        return None
    return spike_info_from_sheet(row, df, sd)


def is_swing_lost_at_anchor(
    df: pd.DataFrame,
    spike: SpikeInfo,
    anchor: date,
    *,
    min_above_pre_spike_pct: float = 8.0,
) -> bool:
    """True when price on anchor classifies as swing lost (same rules as batch status)."""
    current = price_on_date(df, anchor)
    if current is None or current > spike.close_price:
        return False
    return is_swing_lost(
        current,
        spike.peak_price,
        spike.pre_spike_close,
        spike.spike_pct,
        min_above_pre_spike_pct=min_above_pre_spike_pct,
    )


def last_n_closes_on_or_before(df: pd.DataFrame, anchor: date, n: int) -> list[float]:
    """Last n session closes on or before anchor (oldest first)."""
    dates = [d for d in _trading_dates(df) if d <= anchor]
    if len(dates) < n:
        return []
    out: list[float] = []
    for d in dates[-n:]:
        px = price_on_date(df, d)
        if px is None:
            return []
        out.append(px)
    return out


def is_price_stabilized(
    df: pd.DataFrame,
    anchor: date,
    *,
    pct_band: float = 3.0,
    sessions: int = 2,
) -> bool:
    """
    True when the last `sessions` closes (on or before anchor) all lie within
    pct_band % of their midpoint (tight consolidation).
    """
    closes = last_n_closes_on_or_before(df, anchor, sessions)
    if len(closes) < sessions:
        return False
    mid = sum(closes) / len(closes)
    if mid <= 0:
        return False
    for c in closes:
        if abs(c - mid) / mid * 100.0 > pct_band:
            return False
    return True


def _closes_within_band(closes: list[float], pct_band: float) -> bool:
    if not closes:
        return False
    mid = sum(closes) / len(closes)
    if mid <= 0:
        return False
    return all(abs(c - mid) / mid * 100.0 <= pct_band for c in closes)


def find_trailing_base(
    df: pd.DataFrame,
    anchor: date,
    *,
    spike_date: date,
    pct_band: float = 3.0,
    min_sessions: int = 2,
) -> BaseInfo | None:
    """
    Longest trailing consolidation after spike (before anchor): min_sessions+ closes
    within pct_band. base_high = High of the session immediately before the base starts.
    Anchor session is excluded — it is the latest close checked against base_high (d).
    """
    dates = [d for d in _trading_dates(df) if spike_date < d < anchor]
    if len(dates) < min_sessions + 1:
        return None

    for k in range(len(dates), min_sessions - 1, -1):
        base_dates = dates[-k:]
        closes: list[float] = []
        valid = True
        for d in base_dates:
            px = price_on_date(df, d)
            if px is None:
                valid = False
                break
            closes.append(px)
        if not valid or not _closes_within_band(closes, pct_band):
            continue
        start_idx = dates.index(base_dates[0])
        if start_idx < 1:
            continue
        preceding = dates[start_idx - 1]
        base_high = high_on_date(df, preceding)
        if base_high is None:
            continue
        return BaseInfo(
            base_start=base_dates[0],
            base_end=base_dates[-1],
            base_high=base_high,
            num_sessions=k,
        )
    return None


def eval_delayed_ep_entry(
    df: pd.DataFrame,
    spike: SpikeInfo,
    anchor: date,
    current: float,
    cfg: dict[str, Any],
) -> DelayedEpEval:
    """Programmatic delayed EP entry (a–d). result=None when LLM fallback is needed."""
    min_dd = float(cfg.get("delayed_ep_min_drawdown_pct") or 12.0)
    max_dd = float(cfg.get("delayed_ep_max_drawdown_pct") or 20.0)
    max_vol_ratio = float(cfg.get("delayed_ep_max_volume_ratio") or 0.30)
    base_pct = float(cfg.get("delayed_ep_base_pct") or 3.0)
    base_min = int(cfg.get("delayed_ep_base_min_sessions") or 2)

    details: dict[str, Any] = {}
    reasons: list[str] = []

    if current < spike.pre_spike_close:
        return DelayedEpEval(
            result="No",
            reasoning="Below pre-spike close → swing lost.",
            swing_lost=True,
            details={"below_pre_spike_close": True},
        )

    dd_peak = drawdown_vs_spike_peak(current, spike.peak_price)
    if dd_peak is None:
        return DelayedEpEval(result=None, reasoning="", swing_lost=False, details={})

    details["drawdown_pct_from_peak"] = dd_peak
    a_ok = min_dd <= dd_peak <= max_dd
    reasons.append(
        f"(a) peak drawdown {dd_peak}%: {'pass' if a_ok else 'fail'} "
        f"(need {min_dd:g}-{max_dd:g}%)"
    )

    vol_now = volume_on_date(df, anchor)
    if vol_now is None or spike.spike_volume <= 0:
        return DelayedEpEval(
            result=None,
            reasoning="Volume data missing for delayed EP check.",
            swing_lost=False,
            details=details,
        )
    vol_ratio = vol_now / spike.spike_volume
    details["volume_ratio"] = round(vol_ratio, 4)
    b_ok = vol_ratio <= max_vol_ratio
    reasons.append(
        f"(b) volume ratio {vol_ratio:.0%}: {'pass' if b_ok else 'fail'} "
        f"(need ≤{max_vol_ratio:.0%})"
    )

    base = find_trailing_base(
        df,
        anchor,
        spike_date=spike.spike_date,
        pct_band=base_pct,
        min_sessions=base_min,
    )
    if base is None:
        c_ok = False
        d_ok = False
        reasons.append(
            f"(c) no {base_min}+ session base within {base_pct:g}% closes"
        )
    else:
        c_ok = True
        details["base_high"] = base.base_high
        details["base_sessions"] = base.num_sessions
        details["base_start"] = str(base.base_start)
        details["base_end"] = str(base.base_end)
        reasons.append(
            f"(c) base {base.num_sessions} sessions, base_high={base.base_high:.4f}"
        )
        d_ok = current > base.base_high
        reasons.append(
            f"(d) close {current:.4f} vs base_high {base.base_high:.4f}: "
            f"{'pass' if d_ok else 'fail'}"
        )

    reasoning = "; ".join(reasons)
    if a_ok and b_ok and c_ok and d_ok:
        return DelayedEpEval(result="Yes", reasoning=reasoning, swing_lost=False, details=details)
    return DelayedEpEval(result="No", reasoning=reasoning, swing_lost=False, details=details)


def classify_status(
    current: float,
    spike_close: float,
    pre_spike_close: float,
    spike_peak: float,
    spike_pct: float,
    *,
    fall_wait_pct: float,
    fall_swing_lost_pct: float,
    swing_lost_min_above_pre_spike_pct: float = 8.0,
) -> str:
    """
    Wait_SURGING: current > spike close.
    Swing lost: drawdown vs spike peak >= spike_pct AND below min_above pre-spike %.
    Wait_PRICE_FALLING / WAIT_IN_RANGE: drawdown vs spike close (fall_wait / fall_swing_lost).
    """
    if spike_close <= 0 or pre_spike_close <= 0 or spike_peak <= 0:
        return ""

    if current > spike_close:
        return STATUS_WAIT_SURGING

    if is_swing_lost(
        current,
        spike_peak,
        pre_spike_close,
        spike_pct,
        min_above_pre_spike_pct=swing_lost_min_above_pre_spike_pct,
    ):
        return STATUS_SWING_LOST

    dd_spike = drawdown_vs_spike_close(current, spike_close)
    if dd_spike is None:
        return ""
    if dd_spike < fall_wait_pct:
        return STATUS_WAIT_PRICE_FALLING
    if fall_wait_pct <= dd_spike < fall_swing_lost_pct:
        return STATUS_WAIT_IN_RANGE
    return STATUS_WAIT_PRICE_FALLING


def volume_contraction_pct(spike_vol: float, current_vol: float) -> float | None:
    if spike_vol <= 0:
        return None
    return round((spike_vol - current_vol) / spike_vol * 100.0, 2)


def _row_to_bar(row: pd.Series, d: date) -> dict[str, Any]:
    return {
        "date": str(d),
        "open": round(float(row["Open"]), 4),
        "high": round(float(row["High"]), 4),
        "low": round(float(row["Low"]), 4),
        "close": round(float(row["Close"]), 4),
        "volume": int(row["Volume"]),
    }


def _bars_payload(df: pd.DataFrame, spike_date: date, tail: int = 90) -> list[dict[str, Any]]:
    """Daily bars strictly after spike_date (post-spike window for VCP / delayed EP entry)."""
    df = df.sort_values("nyd").reset_index(drop=True)
    out: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        d = pd.Timestamp(row["nyd"]).date()
        if d <= spike_date:
            continue
        out.append(_row_to_bar(row, d))
    return out[-tail:]


def _spike_day_bar_payload(df: pd.DataFrame, spike_date: date) -> list[dict[str, Any]]:
    """Prior trading session + spike session bars (for EP-on-spike-day evaluation)."""
    df = df.sort_values("nyd").reset_index(drop=True)
    dates = _trading_dates(df)
    if spike_date not in dates:
        return []
    idx = dates.index(spike_date)
    out: list[dict[str, Any]] = []
    if idx >= 1:
        prev_d = dates[idx - 1]
        out.append(_row_to_bar(df.iloc[idx - 1], prev_d))
    out.append(_row_to_bar(df.iloc[idx], spike_date))
    return out


def _parse_json_fields(text: str, fields: dict[str, str]) -> dict[str, str]:
    """Parse Gemini JSON; fields maps output key -> yes_no or reason."""
    empty = {k: ("No" if v == "yes_no" else "") for k, v in fields.items()}
    if not text:
        return empty
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", t, re.I)
    if fence:
        t = fence.group(1).strip()
    m = re.search(r"\{[\s\S]*\}", t)
    if not m:
        return empty
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        logger.warning("ticker_analysis: invalid JSON from Gemini")
        return empty
    if not isinstance(data, dict):
        return empty

    out = dict(empty)
    for key, kind in fields.items():
        if kind == "yes_no":
            v = str(data.get(key, "")).strip().lower()
            out[key] = "Yes" if v in ("yes", "y", "true", "1") else "No"
        else:
            r = str(data.get(key, "")).strip()
            out[key] = r[:400] if r else ""
    return out


def entry_setup_from_patterns(patterns: dict[str, str]) -> str:
    """Entry setup? from entry_now flags (VCP / EP / both)."""
    vcp_entry = str(patterns.get("vcp_entry_now", "")).strip().lower() == "yes"
    ep_entry = str(patterns.get("ep_entry_now", "")).strip().lower() == "yes"
    if vcp_entry and ep_entry:
        return "VCP+EP"
    if vcp_entry:
        return "VCP"
    if ep_entry:
        return "EP"
    return ""


def _ta_config() -> dict[str, Any]:
    gem = get_config().get("gemini") or {}
    return gem.get("ticker_analysis") or {}


def _load_combined_prompt() -> str:
    ta_cfg = _ta_config()
    prompt_path = ta_cfg.get("prompt_path")
    if prompt_path:
        p = PROJECT_ROOT / prompt_path if not Path(prompt_path).is_absolute() else Path(prompt_path)
        if p.is_file():
            return p.read_text(encoding="utf-8")
    return get_prompt_template("ticker_analysis_combined")


def _gemini_json_call(template: str, payload: dict[str, Any]) -> str:
    prompt = (
        template
        + "\n\nTICKER DATA (JSON):\n"
        + json.dumps(payload, separators=(",", ":"), default=str)
    )
    return generate(prompt)


def _enabled_steps(llm_matrix: LlmMatrix, status: str) -> list[LlmStep]:
    return [step for step in STEPS if matrix_step_enabled(llm_matrix, status, step)]


def evaluate_ticker_llm(
    symbol: str,
    df: pd.DataFrame,
    spike: SpikeInfo,
    metrics: dict[str, Any],
    requested_steps: list[LlmStep],
    row: TickerAnalysisRow,
) -> dict[str, str]:
    """Single Gemini call for all requested_steps for one ticker."""
    if not requested_steps:
        return {}

    payload: dict[str, Any] = {
        "symbol": symbol,
        "yahoo_symbol": yahoo_ticker(symbol),
        "spike_date": str(spike.spike_date),
        "spike_pct": spike.spike_pct,
        "spike_open": spike.open_price,
        "spike_close": spike.close_price,
        "pre_spike_close": spike.pre_spike_close,
        "metrics": metrics,
        "requested_steps": list(requested_steps),
        "daily_bars": _bars_payload(df, spike.spike_date),
        "spike_day_bars": _spike_day_bar_payload(df, spike.spike_date),
    }
    if "vcp_entry" in requested_steps and "vcp" not in requested_steps:
        prior = str(row.values.get(COL_VCP) or "").strip()
        if prior:
            payload["prior_vcp"] = prior
    if "ep_entry" in requested_steps and "ep" not in requested_steps:
        prior = str(row.values.get(COL_EP) or "").strip()
        if prior:
            payload["prior_ep"] = prior

    raw = _gemini_json_call(_load_combined_prompt(), payload)
    return _parse_json_fields(raw, _COMBINED_JSON_FIELDS)


def _llm_parsed_to_updates(
    parsed: dict[str, str],
    requested_steps: list[LlmStep],
    status: str,
    *,
    extra_entry_flags: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Map combined LLM JSON to spreadsheet columns for requested steps only."""
    updates: dict[str, Any] = {}
    entry_flags: dict[str, str] = dict(extra_entry_flags or {})

    if "vcp" in requested_steps:
        updates[COL_VCP] = parsed.get("vcp", "No")
        updates[COL_VCP_REASON] = parsed.get("vcp_reasoning", "")

    if "ep" in requested_steps:
        updates[COL_EP] = parsed.get("ep", "No")
        updates[COL_EP_REASON] = parsed.get("ep_reasoning", "")

    if "vcp_entry" in requested_steps:
        entry_flags["vcp_entry_now"] = parsed.get("vcp_entry_now", "No")
        entry_reason = parsed.get("vcp_entry_reasoning", "")
        if entry_reason:
            extra = updates.get(COL_VCP_REASON, "")
            updates[COL_VCP_REASON] = (
                f"{extra} | Entry: {entry_reason}".strip(" |")
                if extra
                else f"Entry: {entry_reason}"
            )

    if "ep_entry" in requested_steps:
        entry_flags["ep_entry_now"] = parsed.get("ep_entry_now", "No")
        entry_reason = parsed.get("ep_entry_reasoning", "")
        if entry_reason:
            extra = updates.get(COL_EP_REASON, "")
            updates[COL_EP_REASON] = (
                f"{extra} | Entry: {entry_reason}".strip(" |")
                if extra
                else f"Entry: {entry_reason}"
            )

    if entry_flags and status != STATUS_SWING_LOST:
        updates[COL_ENTRY_SETUP] = entry_setup_from_patterns(entry_flags)

    return updates


def _programmatic_ep_entry_updates(
    ep_eval: DelayedEpEval,
    status: str,
    existing_ep_reason: str = "",
) -> dict[str, Any]:
    """Spreadsheet updates from programmatic delayed EP evaluation (reason only)."""
    if ep_eval.result is None or status == STATUS_SWING_LOST:
        return {}
    updates: dict[str, Any] = {}
    if ep_eval.reasoning:
        prefix = f"{existing_ep_reason} | Entry: {ep_eval.reasoning}".strip(" |")
        updates[COL_EP_REASON] = prefix
    return updates


def run_llm_steps(
    symbol: str,
    df: pd.DataFrame,
    spike: SpikeInfo,
    metrics: dict[str, Any],
    status: str,
    llm_matrix: LlmMatrix,
    row: TickerAnalysisRow,
    *,
    exclude_steps: list[LlmStep] | None = None,
    extra_entry_flags: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Run enabled LLM steps for status in one Gemini call; return partial updates.
    """
    skip = set(exclude_steps or ())
    requested = [s for s in _enabled_steps(llm_matrix, status) if s not in skip]
    if not requested and not extra_entry_flags:
        return {}
    updates: dict[str, Any] = {}
    parsed: dict[str, str] = {}
    if requested:
        try:
            parsed = evaluate_ticker_llm(
                symbol, df, spike, metrics, requested, row
            )
            updates = _llm_parsed_to_updates(
                parsed, requested, status, extra_entry_flags=extra_entry_flags
            )
        except Exception as exc:
            logger.exception("%s: combined LLM failed: %s", symbol, exc)
            return {}
    elif extra_entry_flags and status != STATUS_SWING_LOST:
        updates[COL_ENTRY_SETUP] = entry_setup_from_patterns(extra_entry_flags)
    return updates


def process_ticker_row(
    row: TickerAnalysisRow,
    *,
    cfg: dict[str, Any] | None = None,
    as_of: date | None = None,
    llm_matrix: LlmMatrix | None = None,
) -> ProcessResult:
    cfg = cfg or ticker_analysis_config()
    llm_matrix = llm_matrix or load_matrix()
    as_of = as_of or date.today()
    sym = row.ticker
    updates: dict[str, Any] = {}

    period = str(cfg.get("history_period") or "2y")
    df = _fetch_daily(sym, period)
    if df is None or df.empty:
        logger.warning("%s: no Yahoo daily history", sym)
        return ProcessResult(sym, updates, concluded=True, run_patterns=False)

    min_pct = float(cfg.get("spike_min_pct") or 10.0)
    min_bdays = int(cfg.get("min_business_days_after_spike") or 2)
    fall_wait = float(cfg.get("fall_wait_pct") or 10.0)
    fall_lost = float(cfg.get("fall_swing_lost_pct") or 20.0)
    swing_lost_min_above_pre = float(cfg.get("swing_lost_min_above_pre_spike_pct") or 8.0)
    stabilize_pct = float(cfg.get("stabilize_pct") or 3.0)
    stabilize_sessions = int(cfg.get("stabilize_sessions") or 2)

    spike: SpikeInfo | None = None
    if spike_date_is_empty(row):
        spike = find_last_spike(df, min_pct)
        if spike is None:
            logger.info("%s: no spike >= %.1f%% found", sym, min_pct)
            return ProcessResult(sym, updates, concluded=True, run_patterns=False)
        updates[COL_SPIKE_DATE] = spike.spike_date
        updates[COL_SPIKE_PCT] = spike.spike_pct
        updates[COL_SPIKE_OPEN] = spike.open_price
        updates[COL_SPIKE_CLOSE] = spike.close_price
    else:
        sd = spike_date_from_row(row)
        if sd is None:
            return ProcessResult(sym, updates, concluded=True, run_patterns=False)
        spike = spike_info_from_sheet(row, df, sd)
        if spike is None:
            logger.warning("%s: could not resolve anchored spike for %s", sym, sd)
            return ProcessResult(sym, updates, concluded=True, run_patterns=False)
        if _to_float(row.values.get(COL_SPIKE_PCT)) is None:
            updates[COL_SPIKE_PCT] = spike.spike_pct
        if _to_float(row.values.get(COL_SPIKE_OPEN)) is None:
            updates[COL_SPIKE_OPEN] = spike.open_price
        if _to_float(row.values.get(COL_SPIKE_CLOSE)) is None:
            updates[COL_SPIKE_CLOSE] = spike.close_price

    anchor = latest_trading_day(df, as_of)
    if anchor is None:
        return ProcessResult(sym, updates, concluded=True, run_patterns=False)

    bdays = business_days_since_spike(df, spike.spike_date, anchor)
    if bdays < min_bdays:
        logger.info("%s: only %d session(s) after spike; need %d", sym, bdays, min_bdays)
        return ProcessResult(sym, updates, concluded=False, run_patterns=False)

    current = price_on_date(df, anchor)
    if current is None:
        return ProcessResult(sym, updates, concluded=True, run_patterns=False)

    if spike.pre_spike_close <= 0:
        logger.warning("%s: invalid pre_spike_close for spike %s", sym, spike.spike_date)
        return ProcessResult(sym, updates, concluded=True, run_patterns=False)

    pct_pre = pct_vs_pre_spike(current, spike.pre_spike_close)
    dd_spike = drawdown_vs_spike_close(current, spike.close_price)
    dd_peak = drawdown_vs_spike_peak(current, spike.peak_price)
    updates[COL_CURRENT_PRICE] = round(current, 4)
    if pct_pre is not None:
        updates[COL_PRICE_PCT] = pct_pre

    status = classify_status(
        current,
        spike.close_price,
        spike.pre_spike_close,
        spike.peak_price,
        spike.spike_pct,
        fall_wait_pct=fall_wait,
        fall_swing_lost_pct=fall_lost,
        swing_lost_min_above_pre_spike_pct=swing_lost_min_above_pre,
    )
    updates[COL_STATUS] = status

    stabilized = is_price_stabilized(
        df, anchor, pct_band=stabilize_pct, sessions=stabilize_sessions
    )
    if status == STATUS_SWING_LOST:
        updates[COL_PRICE_STABILIZED] = ""
    else:
        updates[COL_PRICE_STABILIZED] = "Yes" if stabilized else "No"

    vol_now = volume_on_date(df, anchor)
    if vol_now is not None:
        vc = volume_contraction_pct(spike.spike_volume, vol_now)
        if vc is not None:
            updates[COL_VOL_CONTRACTED] = vc

    run_patterns = any_step_enabled_for_status(llm_matrix, status)
    llm_exclude: list[LlmStep] = []
    extra_entry_flags: dict[str, str] = {}

    if matrix_step_enabled(llm_matrix, status, "ep_entry"):
        ep_eval = eval_delayed_ep_entry(df, spike, anchor, current, cfg)
        if ep_eval.swing_lost:
            status = STATUS_SWING_LOST
            updates[COL_STATUS] = status
            updates[COL_PRICE_STABILIZED] = ""
        if ep_eval.result is not None:
            llm_exclude.append("ep_entry")
            extra_entry_flags["ep_entry_now"] = ep_eval.result
            prog = _programmatic_ep_entry_updates(
                ep_eval,
                status,
                str(row.values.get(COL_EP_REASON) or ""),
            )
            updates.update(prog)

    if run_patterns:
        metrics = {
            "status": status,
            "price_stabilized": stabilized,
            "current_price": current,
            "spike_close": spike.close_price,
            "spike_peak": spike.peak_price,
            "pre_spike_close": spike.pre_spike_close,
            "price_pct_from_pre_spike": pct_pre,
            "drawdown_pct_from_spike_close": dd_spike,
            "drawdown_pct_from_spike_peak": dd_peak,
            "business_days_since_spike": bdays,
            "anchor_trade_date": str(anchor),
            "stabilize_pct": stabilize_pct,
            "stabilize_sessions": stabilize_sessions,
        }
        llm_updates = run_llm_steps(
            sym,
            df,
            spike,
            metrics,
            status,
            llm_matrix,
            row,
            exclude_steps=llm_exclude,
            extra_entry_flags=extra_entry_flags or None,
        )
        updates.update(llm_updates)
    elif extra_entry_flags and status != STATUS_SWING_LOST:
        updates[COL_ENTRY_SETUP] = entry_setup_from_patterns(extra_entry_flags)

    return ProcessResult(sym, updates, concluded=True, run_patterns=run_patterns)


def _row_snapshot(row: TickerAnalysisRow, updates: dict[str, Any]) -> dict[str, Any]:
    """Full canonical column values after applying updates."""
    merged = dict(row.values)
    merged.update(updates)
    merged[COL_TICKER] = row.ticker
    return {h: merged.get(h) for h in DEFAULT_HEADERS}


def run_ticker_analysis(
    *,
    max_tickers: int | None = None,
    tickers_filter: set[str] | None = None,
    llm_matrix: LlmMatrix | None = None,
    on_ticker_done: Callable[[str, int, int], None] | None = None,
) -> tuple[int, int]:
    cfg = ticker_analysis_config()
    path = cfg["spreadsheet_path"]
    sheet = cfg["sheet_name"]
    swing_sheet = str(cfg.get("swing_lost_sheet_name") or "Swing lost")
    delay = float(cfg.get("delay_between_tickers_seconds") or 0)
    matrix = llm_matrix or load_matrix()

    col_map, rows = load_ticker_analysis_rows(path, sheet)
    eligible = [
        r
        for r in rows
        if not tickers_filter or r.ticker in tickers_filter
    ]
    if max_tickers is not None:
        eligible = eligible[:max_tickers]
    total = len(eligible)
    processed = 0
    pending_swing_lost: list[tuple[int, dict[str, Any]]] = []
    for row in eligible:
        logger.info("Processing %s (row %d)", row.ticker, row.row_index)
        result = process_ticker_row(row, cfg=cfg, llm_matrix=matrix)
        if result.updates:
            write_row_updates(path, sheet, col_map, row, result.updates)
            status = result.updates.get(COL_STATUS) or row.values.get(COL_STATUS)
            if status == STATUS_SWING_LOST:
                pending_swing_lost.append(
                    (row.row_index, _row_snapshot(row, result.updates))
                )
        processed += 1
        if on_ticker_done is not None:
            on_ticker_done(row.ticker, processed, total)
        if delay > 0:
            time.sleep(delay)

    moved = 0
    if pending_swing_lost:
        moved = move_rows_to_swing_lost_sheet(
            path,
            source_sheet=sheet,
            swing_sheet=swing_sheet,
            rows=pending_swing_lost,
        )
        logger.info(
            "Moved %d Swing lost ticker(s) from %r to %r",
            moved,
            sheet,
            swing_sheet,
        )
    return processed, moved
