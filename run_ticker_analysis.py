#!/usr/bin/env python3
"""Run Ticker_Analysis workflow on data/Stocks.xlsx (config/ticker_analysis.yaml)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.analysis.ticker_analysis import run_ticker_analysis
from src.analysis.ticker_analysis_llm_matrix import DEFAULT_MATRIX_PATH, load_matrix
from src.analysis.ticker_analysis_sheet import ensure_ticker_analysis_sheet, ticker_analysis_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Update Ticker_Analysis sheet in Stocks.xlsx")
    parser.add_argument(
        "--max-tickers",
        type=int,
        default=None,
        help="Process at most N tickers (for testing)",
    )
    parser.add_argument(
        "--ticker",
        action="append",
        dest="tickers",
        help="Only process these symbols (repeatable)",
    )
    parser.add_argument(
        "--ensure-sheet",
        action="store_true",
        help="Only create/migrate Ticker_Analysis tab from Stocks.ods if missing",
    )
    parser.add_argument(
        "--llm-matrix",
        type=Path,
        default=None,
        help=f"YAML LLM step matrix (default: {DEFAULT_MATRIX_PATH.name})",
    )
    args = parser.parse_args()

    cfg = ticker_analysis_config()
    path = cfg["spreadsheet_path"]
    sheet = cfg["sheet_name"]
    ensure_ticker_analysis_sheet(path, sheet)

    if args.ensure_sheet:
        print(f"Sheet {sheet!r} ready in {path}")
        return 0

    filt = {t.strip().upper() for t in args.tickers} if args.tickers else None
    matrix_path = args.llm_matrix or DEFAULT_MATRIX_PATH
    llm_matrix = load_matrix(matrix_path)
    processed, moved = run_ticker_analysis(
        max_tickers=args.max_tickers,
        tickers_filter=filt,
        llm_matrix=llm_matrix,
    )
    swing_tab = cfg.get("swing_lost_sheet_name") or "Swing lost"
    msg = f"Processed {processed} ticker(s); workbook: {path}"
    if moved:
        msg += f"; moved {moved} to {swing_tab!r}"
    print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
