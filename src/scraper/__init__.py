from .kiplinger import scrape_earnings_calendar, to_raw_text
from .nasdaq import scrape_earnings_calendar_nasdaq

# Backwards-compatible exports:
# - scrape_earnings_calendar -> Kiplinger calendar
# Additional:
# - scrape_earnings_calendar_nasdaq -> Nasdaq calendar (per-date)

__all__ = [
    "scrape_earnings_calendar",
    "scrape_earnings_calendar_nasdaq",
    "to_raw_text",
]
