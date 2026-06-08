"""Convert March 2nd tickers CSV to xlsx for the workflow."""
import csv
from pathlib import Path

from openpyxl import Workbook

DATA_DIR = Path(__file__).resolve().parent / "data"
CSV_PATH = DATA_DIR / "2026-03-02_tickers.csv"
XLSX_PATH = DATA_DIR / "2026-03-02_tickers.xlsx"

events = []
with open(CSV_PATH, encoding="utf-8") as f:
    for row in csv.DictReader(f):
        events.append(row)

wb = Workbook()
ws_tickers = wb.active
ws_tickers.title = "Tickers"
ws_tickers.append(["ticker", "company", "date", "session"])
for e in events:
    ws_tickers.append([
        e.get("ticker", ""),
        e.get("company", ""),
        e.get("date", ""),
        e.get("session", ""),
    ])

ws_list = wb.create_sheet("Ticker list")
unique_tickers = sorted({str(e.get("ticker", "")).strip().upper() for e in events if e.get("ticker")})
ws_list["A1"] = ",".join(unique_tickers)
wb.save(XLSX_PATH)
print(f"Created {XLSX_PATH} with {len(unique_tickers)} tickers")
