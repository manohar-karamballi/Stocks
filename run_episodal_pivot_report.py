"""Read Robinhood screener file by date, fetch Yahoo Finance metrics, write episodal pivot xlsx."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.analysis.episodal_pivot import run_report


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Analyze tickers from robinhood_screener_YYYYMMDD*.csv for episodal pivot heuristics."
    )
    p.add_argument(
        "--date",
        default=None,
        help="YYYYMMDD matching robinhood_screener_YYYYMMDD* in data/. If omitted, prompt or use today.",
    )
    p.add_argument(
        "--file",
        type=Path,
        default=None,
        help="Explicit screener CSV/XLSX path (overrides --date discovery).",
    )
    p.add_argument(
        "--delay",
        type=float,
        default=0.25,
        help="Seconds between Yahoo Finance ticker requests (default 0.25).",
    )
    p.add_argument(
        "--max-tickers",
        type=int,
        default=None,
        help="Process only first N tickers (testing).",
    )
    p.add_argument(
        "--no-prompt",
        action="store_true",
        help="Do not prompt for date; use --date or today.",
    )
    p.add_argument(
        "--scheduled",
        action="store_true",
        help="Non-interactive: use calendar date in DAILY_JOBS_TZ (default America/New_York); no date prompt.",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    if args.scheduled and args.date is not None:
        raise SystemExit("Do not pass --date together with --scheduled.")
    default = date.today().strftime("%Y%m%d")
    d = args.date
    if args.scheduled:
        tz_name = os.environ.get("DAILY_JOBS_TZ", "America/New_York")
        d = datetime.now(ZoneInfo(tz_name)).date().strftime("%Y%m%d")
    elif d is None and not args.no_prompt and sys.stdin.isatty():
        r = input(f"Enter screener file date YYYYMMDD [{default}]: ").strip()
        d = r or default
    elif d is None:
        d = default

    if len(d) != 8 or not d.isdigit():
        raise SystemExit(f"Invalid date {d!r}; expected YYYYMMDD.")

    src, out = run_report(d, screener_path=args.file, delay_s=args.delay, limit=args.max_tickers)
    print(f"Screener: {src}")
    print(f"Wrote: {out}")


if __name__ == "__main__":
    main()
