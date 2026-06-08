"""Tests for moving Swing lost rows to the archive sheet."""

from __future__ import annotations

import tempfile
from pathlib import Path

from openpyxl import Workbook

from src.analysis.ticker_analysis_sheet import (
    COL_STATUS,
    COL_TICKER,
    DEFAULT_HEADERS,
    move_rows_to_swing_lost_sheet,
)


def test_move_rows_to_swing_lost_sheet() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Stocks.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Ticker_Analysis"
        for col, hdr in enumerate(DEFAULT_HEADERS, start=1):
            ws.cell(1, col, hdr)
        ws.cell(2, 1, "AAA")
        ws.cell(2, 2, "Swing lost")
        ws.cell(2, 11, 50.0)
        ws.cell(3, 1, "BBB")
        ws.cell(3, 2, "WAIT_IN_RANGE")
        wb.save(path)
        wb.close()

        n = move_rows_to_swing_lost_sheet(
            path,
            source_sheet="Ticker_Analysis",
            swing_sheet="Swing lost",
            rows=[(2, {COL_TICKER: "AAA", COL_STATUS: "Swing lost"})],
        )
        assert n == 1

        from openpyxl import load_workbook

        wb = load_workbook(path)
        assert "Swing lost" in wb.sheetnames
        sl = wb["Swing lost"]
        assert sl.cell(2, 1).value == "AAA"
        assert sl.cell(2, 2).value == "Swing lost"
        ta = wb["Ticker_Analysis"]
        assert ta.cell(2, 1).value == "BBB"
        assert ta.max_row == 2
        wb.close()
