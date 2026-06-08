"""Show daily breakdown of scraped tickers."""
import sys
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.scraper import scrape_earnings_calendar

if __name__ == "__main__":
    events = scrape_earnings_calendar()
    
    # Group by date and session
    by_date_session = defaultdict(lambda: {"before_open": 0, "after_close": 0})
    by_date = defaultdict(list)
    
    for e in events:
        date = e.get("date", "TBD")
        session = e.get("session", "unknown")
        by_date_session[date][session] += 1
        by_date[date].append(e)
    
    print("=" * 70)
    print("DAILY BREAKDOWN OF EARNINGS TICKERS")
    print("=" * 70)
    print()
    
    total_before = 0
    total_after = 0
    
    for date in sorted(by_date_session.keys()):
        counts = by_date_session[date]
        before = counts["before_open"]
        after = counts["after_close"]
        total = before + after
        total_before += before
        total_after += after
        
        print(f"{date}:")
        print(f"  Before Market Open: {before:3d}")
        print(f"  After Market Close: {after:3d}")
        print(f"  Total:             {total:3d}")
        print()
    
    print("=" * 70)
    print(f"GRAND TOTAL: {len(events)} tickers")
    print(f"  Before Market Open: {total_before:3d}")
    print(f"  After Market Close: {total_after:3d}")
    print("=" * 70)
