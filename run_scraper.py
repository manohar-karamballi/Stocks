"""Scrape earnings calendars (Kiplinger or Nasdaq) and write CSV/xlsx outputs."""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date as _date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from openpyxl import Workbook

from src.config_loader import get_config
from src.scraper import (
    scrape_earnings_calendar,
    scrape_earnings_calendar_nasdaq,
    to_raw_text,
)

DATA_DIR = Path(__file__).resolve().parent / "data"


def _write_week_tickers_csv(events: list[dict[str, Any]], base_name: str) -> Path:
    """Write data/<base_name>.csv (ticker, company, date, session)."""
    path = DATA_DIR / f"{base_name}.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ticker", "company", "date", "session"])
        w.writeheader()
        for e in events:
            w.writerow(
                {
                    "ticker": e.get("ticker", ""),
                    "company": e.get("company", ""),
                    "date": e.get("date", ""),
                    "session": e.get("session", ""),
                }
            )
    return path


def _week_from_events(events: list[dict[str, Any]]) -> str:
    """Infer week label (Monday date) from events' dates."""
    dates: list[datetime] = []
    for e in events:
        d = (e.get("date") or "")[:10]
        if d and d != "TBD" and len(d) >= 10:
            try:
                dates.append(datetime.strptime(d, "%Y-%m-%d"))
            except ValueError:
                pass
    if not dates:
        return datetime.now().strftime("%Y-%m-%d")
    first = min(dates)
    monday = first - timedelta(days=first.weekday())
    return monday.strftime("%Y-%m-%d")


def _build_data_basename(source: str | None, input_date: str | None, week_start: str) -> str:
    """
    Build base filename for data/output files based on inputs.

    Rules:
    - If scraper website name and date are provided, use "<website>_<date>".
    - If only scraper website name is provided, use "<website>_<week_start>".
    - If no inputs are provided, use "default_scraper_<week_start>".
    """
    website = (source or "").strip()
    if website and input_date:
        return f"{website}_{input_date}"
    if website:
        return f"{website}_{week_start}"
    return f"default_scraper_{week_start}"


def _write_week_tickers_xlsx(events: list[dict[str, Any]], base_name: str) -> Path:
    """
    Write data/<base_name>.xlsx.

    Sheet 'Tickers': columns [ticker, company, date, session]
    Sheet 'Ticker list': A1 = comma-separated unique tickers (uppercased).
    """
    path = DATA_DIR / f"{base_name}.xlsx"
    wb = Workbook()
    ws_tickers = wb.active
    ws_tickers.title = "Tickers"
    ws_tickers.append(["ticker", "company", "date", "session"])
    for e in events:
        ws_tickers.append(
            [
                e.get("ticker", ""),
                e.get("company", ""),
                e.get("date", ""),
                e.get("session", ""),
            ]
        )
    ws_list = wb.create_sheet("Ticker list")
    unique_tickers = sorted(
        {str(e.get("ticker", "")).strip().upper() for e in events if e.get("ticker")}
    )
    ws_list["A1"] = ",".join(unique_tickers)
    wb.save(path)
    return path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape earnings calendars from Kiplinger or Nasdaq."
    )
    parser.add_argument(
        "-s",
        "--source",
        choices=["kiplinger", "nasdaq"],
        default="kiplinger",
        help="Which site to scrape (default: kiplinger).",
    )
    parser.add_argument(
        "-d",
        "--date",
        help="Specific date to scrape in YYYY-MM-DD format. "
        "If omitted, scrapes the whole week.",
    )
    return parser.parse_args()


def _get_scraper_settings() -> tuple[dict[str, Any], int, int, float]:
    """
    Return (sites_cfg, timeout, retries, delay) from scraper config.
    """
    cfg = get_config().get("scraper", {}) or {}
    sites_cfg = cfg.get("sites") or {}
    timeout = int(cfg.get("timeout_seconds", 30))
    retries = int(cfg.get("retries", 3))
    delay = float(cfg.get("delay_between_retries_seconds", 2.0))
    return sites_cfg, timeout, retries, delay


def _nasdaq_dates_for_week(anchor: str | None) -> list[str]:
    """
    Given an optional anchor date (YYYY-MM-DD), return Monday–Friday dates for that week.
    If no anchor is provided, use today's date.
    """
    if anchor:
        try:
            base = _date.fromisoformat(anchor)
        except ValueError as e:
            raise ValueError(f"Invalid date format: {anchor!r}. Expected YYYY-MM-DD.") from e
    else:
        base = _date.today()
    monday = base - timedelta(days=base.weekday())
    return [(monday + timedelta(days=i)).isoformat() for i in range(5)]


if __name__ == "__main__":
    args = _parse_args()
    sites_cfg, timeout, retries, delay = _get_scraper_settings()

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if args.source == "kiplinger":
        kip_cfg = sites_cfg.get("kiplinger") or {}
        url = kip_cfg.get("url") or "https://www.kiplinger.com/investing/stocks/17494/next-week-earnings-calendar-stocks"
        print(f"Scraping Kiplinger earnings calendar from {url} ...")
        events = scrape_earnings_calendar(
            url=url,
            timeout=timeout,
            retries=retries,
            delay_between_retries=delay,
        )
        if args.date:
            events = [e for e in events if (e.get("date") or "")[:10] == args.date]
    else:
        nasdaq_cfg = sites_cfg.get("nasdaq") or {}
        # Use documented web URL in config, but the scraper itself talks to the
        # Nasdaq earnings API endpoint. Here we only care about config for logging.
        web_url = nasdaq_cfg.get("url") or "https://www.nasdaq.com/market-activity/earnings"
        print(f"Scraping Nasdaq earnings calendar ({web_url}) ...")
        dates: list[str]
        if args.date:
            dates = [args.date]
        else:
            dates = _nasdaq_dates_for_week(None)

        events = []
        from src.scraper.nasdaq import DEFAULT_NASDAQ_URL  # local import to avoid circulars

        api_url = DEFAULT_NASDAQ_URL
        for d in dates:
            print(f"  - Fetching {d} ...")
            day_events = scrape_earnings_calendar_nasdaq(
                date=d,
                base_url=api_url,
                timeout=timeout,
                retries=retries,
                delay_between_retries=delay,
            )
            events.extend(day_events)

    print(f"Scraped {len(events)} events\n")

    if not events:
        print("No events found; skipping file writes.")
        sys.exit(0)

    week = _week_from_events(events)
    base_name = _build_data_basename(args.source, args.date, week)
    csv_path = _write_week_tickers_csv(events, base_name)
    xlsx_path = _write_week_tickers_xlsx(events, base_name)
    print(f"Wrote {csv_path} and {xlsx_path} ({len(events)} rows)")
    before_open = sum(1 for e in events if e.get("session") == "before_open")
    after_close = sum(1 for e in events if e.get("session") == "after_close")
    unknown = sum(1 for e in events if e.get("session") not in ("before_open", "after_close"))
    print(
        f"Session counts: before_open={before_open}, after_close={after_close}, unknown={unknown}\n"
    )

    for e in events[:20]:
        print(e)
    if len(events) > 20:
        print(f"... and {len(events) - 20} more")
    print("\n--- Raw text (sample) ---")
    print(to_raw_text(events)[:600])
