"""
Stock Price Spike Predictor – single entrypoint to run the full workflow.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.workflow import run_workflow

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Stock Price Spike Predictor workflow."
    )
    parser.add_argument(
        "-p",
        "--portal",
        help=(
            "Optional web portal indicator matching scraper output, e.g. "
            "'kiplinger' or 'nasdaq'. Used together with --date to pick a "
            "specific data file."
        ),
    )
    parser.add_argument(
        "-d",
        "--date",
        help=(
            "Optional date in YYYY-MM-DD. Used together with --portal to select "
            "data/<portal>_<date>.csv/.xlsx."
        ),
    )
    return parser.parse_args()


def _resolve_tickers_excel_from_args(portal: Optional[str], date: Optional[str]) -> Optional[Path]:
    """
    If portal + date are provided, look for data/<portal>_<date>.csv/.xlsx
    and return the corresponding .xlsx path for the workflow.
    """
    if not (portal and date):
        return None

    base_name = f"{portal}_{date}"
    project_root = Path(__file__).resolve().parent
    data_dir = project_root / "data"

    csv_path = data_dir / f"{base_name}.csv"
    xlsx_path = data_dir / f"{base_name}.xlsx"

    if not csv_path.exists() and not xlsx_path.exists():
        raise SystemExit(
            f"No data file found for portal={portal!r}, date={date!r}. "
            f"Expected at least one of: {csv_path.name}, {xlsx_path.name} in {data_dir}"
        )

    # The workflow consumes Excel; run_scraper already creates this alongside the CSV.
    if not xlsx_path.exists():
        raise SystemExit(
            f"Found {csv_path.name} but missing {xlsx_path.name}; "
            "run the scraper again so the Excel ticker file is generated."
        )

    return xlsx_path


def main() -> None:
    args = _parse_args()

    tickers_excel_path = _resolve_tickers_excel_from_args(args.portal, args.date)

    # When tickers_excel_path is None, run_workflow falls back to config /
    # latest data/*.xlsx exactly as before.
    output_path = run_workflow(tickers_excel_path=tickers_excel_path)
    print(f"Done. Output: {output_path}")


if __name__ == "__main__":
    main()
