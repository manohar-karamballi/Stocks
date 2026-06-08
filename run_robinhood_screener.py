"""CLI: export a Robinhood screener to data/ (headed browser, manual login)."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.scraper.robinhood_screener import (
    DEFAULT_SCREENER_URL,
    DEFAULT_PROFILE_DIR,
    run_robinhood_screener,
)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Open Robinhood screener in a visible browser; after you log in, export rows to CSV/XLSX."
    )
    p.add_argument(
        "--url",
        default=DEFAULT_SCREENER_URL,
        help=f"Screener URL (default: {DEFAULT_SCREENER_URL})",
    )
    p.add_argument(
        "--profile-dir",
        type=Path,
        default=None,
        help=f"Chromium user data dir for session persistence (default: {DEFAULT_PROFILE_DIR})",
    )
    p.add_argument(
        "--output",
        "-o",
        default=None,
        help="Output basename (no extension); writes data/<name>.csv and .xlsx. Default: robinhood_screener_<timestamp>",
    )
    p.add_argument(
        "--no-wait-stdin",
        action="store_true",
        help="Do not wait for Enter after load (waits 5s only); less reliable for login.",
    )
    p.add_argument(
        "--date",
        default=None,
        help="YYYYMMDD for output basename robinhood_screener_YYYYMMDD when using --scheduled.",
    )
    p.add_argument(
        "--scheduled",
        action="store_true",
        help=(
            "Automated run: wait after page load then capture (no Enter). "
            "Wait length: SCHEDULED_SCREENER_WAIT_SECONDS in .env (default 120). "
            "Exits with error if zero rows."
        ),
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Open Playwright inspector (page.pause()) after navigation.",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    if args.scheduled and args.no_wait_stdin:
        raise SystemExit("Use either --scheduled or --no-wait-stdin, not both.")
    if args.date is not None:
        d = str(args.date).strip()
        if len(d) != 8 or not d.isdigit():
            raise SystemExit(f"Invalid --date {d!r}; expected YYYYMMDD.")
    scheduled_wait: float | None = None
    if args.scheduled:
        raw = os.environ.get("SCHEDULED_SCREENER_WAIT_SECONDS", "120").strip()
        try:
            scheduled_wait = float(raw)
        except ValueError:
            raise SystemExit(f"Invalid SCHEDULED_SCREENER_WAIT_SECONDS: {raw!r} (expected a number).")
        if scheduled_wait < 0:
            scheduled_wait = 0.0
    wait_stdin = not args.no_wait_stdin and not args.scheduled
    out_base = args.output
    if args.scheduled and not out_base:
        if args.date:
            ymd = str(args.date).strip()
        else:
            tz_name = os.environ.get("DAILY_JOBS_TZ", "America/New_York")
            ymd = datetime.now(ZoneInfo(tz_name)).strftime("%Y%m%d")
        out_base = f"robinhood_screener_{ymd}"
    run_robinhood_screener(
        screener_url=args.url,
        profile_dir=args.profile_dir,
        output_basename=out_base,
        wait_stdin=wait_stdin,
        debug_pause=args.debug,
        scheduled_wait_seconds=scheduled_wait,
        fail_if_empty=bool(args.scheduled),
    )


if __name__ == "__main__":
    main()
