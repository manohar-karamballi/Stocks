"""
Heuristic episodic pivot screening using Yahoo Finance data (via yfinance).

Not financial advice. "Potential Episodal Pivot" uses gap, volume surge, and prior
trend only (catalyst is not evaluated).
"""

from __future__ import annotations

import csv
import json
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

NYSE_TZ = ZoneInfo("America/New_York")

from src.config_loader import PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
OUTPUT_DIR = PROJECT_ROOT / "output"

GAP_MIN_PCT = 0.08
VOLUME_SURGE_MIN_VS_MA20 = 2.0
VOLUME_SURGE_MAX_VS_MA20 = 15.0
VOLUME_3X_MA_REPORT = 3.0
PRIOR_TREND_MAX_RETURN = 0.03


def yahoo_ticker(symbol: str) -> str:
    s = str(symbol).strip().upper()
    return s.replace(".", "-") if s else s


def parse_yyyymmdd(s: str) -> date:
    return datetime.strptime(s, "%Y%m%d").date()


def find_robinhood_screener_files(trading_date: str) -> list[Path]:
    """Paths under data/ matching ``robinhood_screener_{YYYYMMDD}*`` (csv/xlsx).

    Sorted **newest first**: primary key is ``st_mtime`` descending; ``name`` descending
    breaks ties so timestamped exports (e.g. ``..._20260514_153022.csv``) rank after
    ``..._20260514.csv`` when mtimes are equal or very close.
    """
    pat = f"robinhood_screener_{trading_date}"
    found: list[Path] = []
    if not DATA_DIR.is_dir():
        return found
    for p in DATA_DIR.iterdir():
        if p.is_file() and p.name.startswith(pat) and p.suffix.lower() in (".csv", ".xlsx"):
            found.append(p)
    return sorted(found, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def _norm_key(k: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _float_cell(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_robinhood_historicals(cell: str) -> list[dict[str, Any]]:
    if not cell or not str(cell).strip().startswith("["):
        return []
    try:
        data = json.loads(cell)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _hist_bar_close_open_vol(bar: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    def gf(*keys: str) -> float | None:
        for k in keys:
            if k in bar and bar[k] not in (None, ""):
                return _float_cell(bar[k])
        return None

    c = gf("close_price", "close", "adjusted_close_equity", "close_price_equity")
    o = gf("open_price", "open", "open_price_equity")
    v = gf("volume", "equity_volume")
    return c, o, v


def extract_screener_prefill(raw: dict[str, str]) -> dict[str, Any]:
    """Spreadsheet-first: map row + embedded historicals to metrics when available."""
    out: dict[str, Any] = {}
    nk = {_norm_key(k): (k, v) for k, v in raw.items()}

    def by_norm(*parts: str) -> Any:
        target = "".join(parts)
        for nkey, (_orig, val) in nk.items():
            if nkey == target or target in nkey:
                return val
        return None

    prev = _float_cell(by_norm("adjustedpreviousclose")) or _float_cell(
        raw.get("adjusted_previous_close") or raw.get("previous_close")
    )
    if prev is not None:
        out["prefill_prev_close"] = prev

    last_c = _float_cell(raw.get("last_trade_price")) or _float_cell(by_norm("lasttradeprice"))
    if last_c is not None:
        out["prefill_last_close"] = last_c

    vol = _float_cell(raw.get("volume")) or _float_cell(by_norm("volume"))
    if vol is not None:
        out["prefill_volume_latest"] = int(vol)

    for key in raw:
        lk = key.lower().replace(" ", "")
        if "trailing" in lk and "pe" in lk:
            pe = _float_cell(raw[key])
            if pe is not None:
                out["prefill_trailing_pe"] = pe
                break
        if lk in ("pe_ratio", "trailing_pe"):
            pe = _float_cell(raw[key])
            if pe is not None:
                out["prefill_trailing_pe"] = pe
        if lk == "forward_pe":
            pe = _float_cell(raw[key])
            if pe is not None:
                out["prefill_forward_pe"] = pe

    hist_key = next((k for k in raw if _norm_key(k) == "historicals"), None)
    if not hist_key:
        hist_key = next((k for k in raw if "historical" in _norm_key(k)), None)
    bars = _parse_robinhood_historicals(str(raw.get(hist_key or "", "")))
    if len(bars) >= 10:
        out["_hist_bars"] = bars
    return out


def company_name_from_screener_row(raw: dict[str, str] | None) -> str:
    """Best-effort display name from Robinhood screener export (CSV/XLSX row)."""
    if not raw:
        return ""
    for key in ("simple_name", "name", "dom_link_text"):
        v = raw.get(key)
        if v is not None and str(v).strip():
            return str(v).strip()
    lowered = {str(k).lower(): v for k, v in raw.items()}
    for key in ("simple_name", "name", "dom_link_text"):
        v = lowered.get(key)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def _begins_at_utc(bar: dict[str, Any]) -> datetime | None:
    raw = bar.get("begins_at") or bar.get("date") or bar.get("session_date")
    if not raw:
        return None
    s = str(raw).replace("Z", "+00:00")
    try:
        ts = datetime.fromisoformat(s)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def daily_ohlcv_from_intraday_bars(bars: list[dict[str, Any]]) -> pd.DataFrame | None:
    """
    One row per NYSE calendar date (America/New_York) from Robinhood intraday bars.
    Open = first bar of day, Close = last, High/Low max/min, Volume = sum.
    """
    rows: list[tuple[datetime, date, float, float, float, float, float]] = []
    for b in bars:
        ts = _begins_at_utc(b)
        if ts is None:
            continue
        ny_d = ts.astimezone(NYSE_TZ).date()
        c, o, v = _hist_bar_close_open_vol(b)
        if c is None or o is None or v is None:
            continue
        hi = _float_cell(b.get("high_price")) or max(float(o), float(c))
        lo = _float_cell(b.get("low_price")) or min(float(o), float(c))
        rows.append((ts, ny_d, float(o), float(hi), float(lo), float(c), float(v)))
    if len(rows) < 80:
        return None
    df = pd.DataFrame(rows, columns=["ts", "nyd", "o", "hi", "lo", "c", "v"])
    df = df.sort_values("ts")
    daily = (
        df.groupby("nyd", sort=True, as_index=False)
        .agg(
            Open=("o", "first"),
            High=("hi", "max"),
            Low=("lo", "min"),
            Close=("c", "last"),
            Volume=("v", "sum"),
        )
    )
    if len(daily) < 40:
        return None
    return daily


def _yf_index_to_ny_date(ts: Any) -> date:
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        try:
            t = t.tz_localize(NYSE_TZ, ambiguous=True, nonexistent="shift_forward")
        except TypeError:
            t = t.tz_localize(NYSE_TZ)
    else:
        t = t.tz_convert(NYSE_TZ)
    return t.date()


def yahoo_daily_ohlcv(t: yf.Ticker) -> pd.DataFrame | None:
    try:
        h = t.history(period="2y", interval="1d", auto_adjust=True)
    except Exception:
        return None
    if h is None or h.empty:
        return None
    h = h.dropna(subset=["Open", "Close", "Volume"])
    if h.empty:
        return None
    out = pd.DataFrame(
        {
            "nyd": [_yf_index_to_ny_date(x) for x in h.index],
            "Open": h["Open"].astype(float),
            "High": h["High"].astype(float),
            "Low": h["Low"].astype(float),
            "Close": h["Close"].astype(float),
            "Volume": h["Volume"].astype(float),
        }
    )
    out = out.sort_values("nyd").reset_index(drop=True)
    return out


def resolve_anchor_trade_date(sorted_dates: list[date], report_date: date) -> tuple[date | None, str]:
    """
    NYSE-oriented calendar: report_date is a plain calendar date (YYYYMMDD).
    - Exact match if we have a daily bar for that NY session date.
    - Else use the latest trading day on or before report_date (weekends/holidays).
    - If all data is strictly after report_date, no anchor.
    """
    sd = sorted(set(sorted_dates))
    if not sd:
        return None, "no_trading_days"
    if report_date in sd:
        return report_date, "exact"
    before = [d for d in sd if d <= report_date]
    if before:
        return max(before), "fallback_on_or_before_report_date"
    return None, "no_data_on_or_before_report_date"


def compute_daily_metrics_for_report(df: pd.DataFrame, report_date: date) -> tuple[dict[str, Any] | None, str]:
    """
    Gap on anchor D: (Open[D] - Close[D-1]) / Close[D-1] using prior trading day in this frame.
    Close gap on anchor D: (Close[D] - Close[D-1]) / Close[D-1].
    Volume vs MA20: Volume[D] / mean(Volume of 20 completed sessions before D).
    Prior trend: total return of daily closes from D-35 .. D-6 (30 sessions), exclusive of last 5 sessions before D.
    """
    df = df.sort_values("nyd").reset_index(drop=True)
    dates = [pd.Timestamp(d).date() for d in df["nyd"].tolist()]
    anchor, how = resolve_anchor_trade_date(dates, report_date)
    if anchor is None:
        return None, how
    try:
        idx = dates.index(anchor)
    except ValueError:
        return None, "anchor_not_in_frame"
    if idx < 1:
        return None, "no_prior_trading_day"
    prev_close = float(df.iloc[idx - 1]["Close"])
    open_d = float(df.iloc[idx]["Open"])
    close_d = float(df.iloc[idx]["Close"])
    vol_d = float(df.iloc[idx]["Volume"])
    gap_frac = (open_d - prev_close) / prev_close if prev_close > 0 else 0.0
    close_gap_frac = (close_d - prev_close) / prev_close if prev_close > 0 else 0.0
    if idx < 21:
        return None, "need_21_days_for_vol_ma20"
    vol_ma20 = float(df.iloc[idx - 20 : idx]["Volume"].mean())
    nback = min(60, idx)
    vol_ma60 = float(df.iloc[idx - nback : idx]["Volume"].mean())
    vol_ratio = vol_d / vol_ma20 if vol_ma20 > 0 else 0.0
    if idx < 36:
        return None, "need_36_days_for_prior_trend_window"
    seg = df.iloc[idx - 35 : idx - 5]
    if len(seg) < 20:
        return None, "prior_trend_segment_too_short"
    c0 = float(seg["Close"].iloc[0])
    c1 = float(seg["Close"].iloc[-1])
    prior_ret = (c1 / c0 - 1.0) if c0 > 0 else 0.0
    out: dict[str, Any] = {
        "prev_close": prev_close,
        "last_open": open_d,
        "last_close": close_d,
        "volume_latest": int(vol_d),
        "volume_ma_20": int(vol_ma20),
        "volume_ma_60": int(vol_ma60),
        "volume_vs_ma20_ratio": vol_ratio,
        "gap_up_pct": gap_frac * 100,
        "gap_close_pct": close_gap_frac * 100,
        "prior_window_return": prior_ret,
        "anchor_trade_date": str(anchor),
        "anchor_date_resolution": how,
        "report_date_requested": str(report_date),
    }
    return out, "ok"


def load_screener_symbol_rows(path: Path) -> list[tuple[str, dict[str, str]]]:
    out: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    suf = path.suffix.lower()
    if suf == ".csv":
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            r = csv.DictReader(f)
            if not r.fieldnames:
                raise ValueError(f"Empty CSV: {path}")
            sym_key = next((h for h in r.fieldnames if h.lower() == "symbol"), None)
            if not sym_key:
                raise ValueError(f"No 'symbol' column in {path}")
            for row in r:
                sym = (row.get(sym_key) or "").strip().upper()
                if not sym or not re.match(r"^[A-Z0-9.-]{1,12}$", sym):
                    continue
                if sym in seen:
                    continue
                seen.add(sym)
                out.append((sym, {str(k): ("" if v is None else str(v)) for k, v in row.items()}))
    elif suf == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            wb.close()
            return []
        headers = [str(h) if h is not None else "" for h in header]
        cols = [h.lower() for h in headers]
        if "symbol" not in cols:
            wb.close()
            raise ValueError(f"No 'symbol' column in {path}")
        idx = cols.index("symbol")
        for row in rows:
            if row is None or idx >= len(row):
                continue
            sym = str(row[idx] or "").strip().upper()
            if not sym or not re.match(r"^[A-Z0-9.-]{1,12}$", sym):
                continue
            if sym in seen:
                continue
            seen.add(sym)
            raw = {
                headers[i]: ("" if row[i] is None else str(row[i]))
                for i in range(min(len(headers), len(row)))
            }
            out.append((sym, raw))
        wb.close()
    else:
        raise ValueError(f"Unsupported format: {path}")
    return out


def load_tickers_from_screener(path: Path) -> list[str]:
    return [s for s, _ in load_screener_symbol_rows(path)]


def analyze_ticker(
    symbol: str,
    report_date: date,
    delay_s: float = 0.25,
    screener_row: dict[str, str] | None = None,
) -> dict[str, Any]:
    ysym = yahoo_ticker(symbol)
    out: dict[str, Any] = {
        "symbol": symbol,
        "company_name": company_name_from_screener_row(screener_row),
        "yahoo_symbol": ysym,
        "report_date_requested": str(report_date),
    }
    sources: list[str] = []

    def yf_pause() -> None:
        if delay_s > 0:
            time.sleep(delay_s)

    def _fpe(v: Any) -> Any:
        if v is None:
            return ""
        try:
            return float(v)
        except (TypeError, ValueError):
            return ""

    prefill = extract_screener_prefill(screener_row or {})
    t = yf.Ticker(ysym)

    daily: pd.DataFrame | None = None
    bars = prefill.get("_hist_bars")
    if isinstance(bars, list) and bars:
        daily = daily_ohlcv_from_intraday_bars(bars)
        if daily is not None:
            sources.append("screener_intraday_to_daily_ny")

    met: dict[str, Any] | None = None
    err = ""
    if daily is not None:
        met, err = compute_daily_metrics_for_report(daily, report_date)

    if met is None:
        yf_pause()
        daily = yahoo_daily_ohlcv(t)
        if daily is None or daily.empty:
            out["error"] = err or "no_yahoo_daily_history"
            return out
        sources.append("yahoo_daily")
        met, err = compute_daily_metrics_for_report(daily, report_date)
        if met is None:
            out["error"] = err or "daily_metrics_failed"
            return out

    gap_frac = float(met["gap_up_pct"]) / 100.0
    prior_window_return = float(met["prior_window_return"])
    prev_close = float(met["prev_close"])
    last_open = float(met["last_open"])
    last_close = float(met["last_close"])
    last_vol = float(met["volume_latest"])
    vol_ma20 = float(met["volume_ma_20"])
    vol_ma60 = float(met["volume_ma_60"])
    vol_ratio_ma20 = float(met["volume_vs_ma20_ratio"])

    trend_ok = prior_window_return <= PRIOR_TREND_MAX_RETURN
    vol_surge_ok = VOLUME_SURGE_MIN_VS_MA20 <= vol_ratio_ma20 <= VOLUME_SURGE_MAX_VS_MA20
    gap_ok = gap_frac >= GAP_MIN_PCT
    vol_3x_ma = vol_ratio_ma20 >= VOLUME_3X_MA_REPORT
    close_gap_frac = (last_close - prev_close) / prev_close if prev_close > 0 else 0.0

    trailing_pe: Any = prefill.get("prefill_trailing_pe")
    forward_pe: Any = prefill.get("prefill_forward_pe")
    need_info = trailing_pe in (None, "") or forward_pe in (None, "")
    if need_info:
        yf_pause()
        try:
            info = t.info or {}
        except Exception:
            info = {}
        if trailing_pe in (None, ""):
            trailing_pe = _fpe(info.get("trailingPE"))
        if forward_pe in (None, ""):
            forward_pe = _fpe(info.get("forwardPE"))
        if info:
            sources.append("yahoo_info")

    potential = bool(gap_ok and vol_surge_ok and trend_ok)
    out["data_sources"] = "+".join(dict.fromkeys(sources))

    out.update(
        {
            "anchor_trade_date": met.get("anchor_trade_date", ""),
            "anchor_date_resolution": met.get("anchor_date_resolution", ""),
            "last_date": met.get("anchor_trade_date", ""),
            "last_close": round(last_close, 4),
            "last_open": round(last_open, 4),
            "prev_close": round(prev_close, 4),
            "gap_up_pct": round(gap_frac * 100, 3),
            "gap_close_pct": round(close_gap_frac * 100, 3),
            "volume_latest": int(last_vol),
            "volume_ma_20": int(vol_ma20) if vol_ma20 == vol_ma20 else "",
            "volume_ma_60": int(vol_ma60) if vol_ma60 == vol_ma60 else "",
            "volume_vs_ma20_ratio": round(vol_ratio_ma20, 3),
            "volume_ge_3x_ma20": vol_3x_ma,
            "trailing_pe": trailing_pe if trailing_pe is not None else "",
            "forward_pe": forward_pe if forward_pe is not None else "",
            "prior_30d_ex_last5d_return_pct": round(prior_window_return * 100, 3),
            "condition_gap_ge_8pct": gap_ok,
            "condition_volume_surge_2x_to_10x_ma20": vol_surge_ok,
            "condition_prior_month_down_or_sideways": trend_ok,
            "Potential Episodal Pivot": potential,
        }
    )
    return out


def rows_to_workbook(rows: list[dict[str, Any]], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    from openpyxl import Workbook

    preferred = [
        "symbol",
        "company_name",
        "yahoo_symbol",
        "report_date_requested",
        "anchor_trade_date",
        "anchor_date_resolution",
        "data_sources",
        "error",
        "last_date",
        "last_close",
        "last_open",
        "prev_close",
        "gap_up_pct",
        "gap_close_pct",
        "volume_latest",
        "volume_ma_20",
        "volume_ma_60",
        "volume_vs_ma20_ratio",
        "volume_ge_3x_ma20",
        "trailing_pe",
        "forward_pe",
        "prior_30d_ex_last5d_return_pct",
        "condition_gap_ge_8pct",
        "condition_volume_surge_2x_to_10x_ma20",
        "condition_prior_month_down_or_sideways",
        "Potential Episodal Pivot",
    ]
    keys: set[str] = set()
    for r in rows:
        keys.update(r.keys())
    ordered = [k for k in preferred if k in keys] + sorted(k for k in keys if k not in preferred)

    wb = Workbook()
    ws = wb.active
    ws.title = "EpisodalPivot"
    ws.append(ordered)
    for r in rows:
        ws.append([r.get(k, "") for k in ordered])
    wb.save(out_path)
    return out_path


def run_report(
    trading_date: str,
    screener_path: Path | None = None,
    delay_s: float = 0.25,
    limit: int | None = None,
) -> tuple[Path, Path]:
    paths = [Path(screener_path)] if screener_path else find_robinhood_screener_files(trading_date)
    if not paths:
        raise FileNotFoundError(
            f"No screener file for date {trading_date} under {DATA_DIR} "
            f"(expected robinhood_screener_{trading_date}*.csv or .xlsx)"
        )
    src = paths[0]  # newest matching screener export (see find_robinhood_screener_files)
    report_dt = parse_yyyymmdd(trading_date)
    pairs = load_screener_symbol_rows(src)
    if limit is not None:
        pairs = pairs[:limit]
    if not pairs:
        raise ValueError(f"No tickers in {src}")

    rows = [
        analyze_ticker(sym, report_dt, delay_s=delay_s, screener_row=raw) for sym, raw in pairs
    ]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = OUTPUT_DIR / f"episodal_pivot_{trading_date}_{stamp}.xlsx"
    rows_to_workbook(rows, out)
    return src, out
