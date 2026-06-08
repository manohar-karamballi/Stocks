"""
Run Robinhood screener (scheduled) then episodal pivot report; notify by email.

Designed for launchd/cron on weekdays. Requires SMTP_* in .env (see .env.example).

Usage (from project root, venv active):
  python run_daily_episodal_jobs.py
  python run_daily_episodal_jobs.py --manual   # on-demand: skip slot marker, EP watchlist

See src/workflow/daily_episodal_pipeline.py for the callable implementation.
"""

from __future__ import annotations

import argparse
import sys

from src.workflow.daily_episodal_pipeline import run_daily_episodal_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily episodal screener + pivot + email")
    parser.add_argument(
        "--manual",
        action="store_true",
        help="On-demand run: do not write launchd slot marker; enable EP watchlist (PM rules)",
    )
    parser.add_argument(
        "--date",
        default=None,
        metavar="YYYYMMDD",
        help="Report date for pivot (and screener basename). Default: today in DAILY_JOBS_TZ.",
    )
    parser.add_argument(
        "--skip-screener",
        action="store_true",
        help="Do not run Robinhood screener; use existing data/robinhood_screener_YYYYMMDD* file.",
    )
    parser.add_argument(
        "--run-screener",
        action="store_true",
        help="Force Robinhood screener even when --date is not today.",
    )
    args = parser.parse_args()
    if args.run_screener and args.skip_screener:
        parser.error("Use at most one of --run-screener and --skip-screener.")
    run_screener: bool | None = None
    if args.skip_screener:
        run_screener = False
    elif args.run_screener:
        run_screener = True
    result = run_daily_episodal_pipeline(
        skip_ok_marker=args.manual,
        pm_watchlist=args.manual,
        report_date=args.date,
        run_screener=run_screener,
    )
    for line in result.log_lines:
        print(line, flush=True)
    if result.screener_stdout:
        print(result.screener_stdout, end="" if result.screener_stdout.endswith("\n") else "\n")
    if result.report_stdout:
        print(result.report_stdout, end="" if result.report_stdout.endswith("\n") else "\n")
    if result.screener_stderr:
        print(result.screener_stderr, end="", file=sys.stderr)
    if result.report_stderr:
        print(result.report_stderr, end="", file=sys.stderr)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
