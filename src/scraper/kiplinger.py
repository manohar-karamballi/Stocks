"""
Kiplinger earnings calendar scraper.
Scrapes the weekly earnings calendar page for tickers and announcement dates.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

# Default URL for the weekly earnings calendar
DEFAULT_URL = "https://www.kiplinger.com/investing/stocks/17494/next-week-earnings-calendar-stocks"

# Pattern to match day headers like "Tuesday (2/17)" or "Monday (2/16)"
DAY_HEADER_PATTERN = re.compile(
    r"(Monday|Tuesday|Wednesday|Thursday|Friday)\s*\(\s*(\d{1,2})/(\d{1,2})\s*\)",
    re.IGNORECASE,
)

# Pattern to detect table section headers (before-the-open / after-the-close)
# Match "before the open", "before-the-open", "before market open", etc.
SECTION_BEFORE_OPEN = re.compile(
    r"before[\s\-]?(the\s?)?[\s\-]?(market\s?)?open", re.IGNORECASE
)
SECTION_AFTER_CLOSE = re.compile(
    r"after[\s\-]?(the\s?)?[\s\-]?(market\s?)?close", re.IGNORECASE
)
# Preceding block must mention earnings/report to be the main calendar table (not spotlight/side table)
CALENDAR_HEADER = re.compile(r"earnings|report", re.IGNORECASE)

# Pattern to find ticker-like symbols in parentheses, e.g. (AAPL), ( HD ), (BRK.B)
# Allow optional whitespace inside parens since pages often use " ( HD ) " or " (AAPL) "
TICKER_IN_PARENS = re.compile(r"\(\s*([A-Z]{1,5}(?:\.[A-Z])?)\s*\)")

# False positives to exclude when extracting tickers from prose
TICKER_BLACKLIST = frozenset({
    "A", "I", "AD", "BC", "CD", "EU", "US", "ETF", "CEO", "CFO", "IPO", "NYSE", "SEC",
    "GDP", "EPS", "PE", "IPO", "ETF", "REIT", "OTC", "ATM", "IT", "AI", "ID", "TV",
})


def _extract_tickers_from_text(text: str) -> list[str]:
    """
    Extract ticker-like symbols from prose (e.g. before/after tables).
    Looks for (TICKER) style mentions and returns deduplicated, filtered list.
    """
    found = TICKER_IN_PARENS.findall(text)
    out = []
    seen = set()
    for s in found:
        u = s.strip().upper()
        if not u or u in seen or u in TICKER_BLACKLIST or len(u) > 10:
            continue
        seen.add(u)
        out.append(u)
    return out


def _parse_date_from_day_header(day_name: str, month: str, day: str, year: int = 2026) -> str:
    """Convert (day_name, month, day) to YYYY-MM-DD. Uses year for the week."""
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _find_symbol_column_index(headers: list[str]) -> int | None:
    """Return index of 'Symbol' column (case-insensitive)."""
    for i, h in enumerate(headers):
        if str(h).strip().lower() == "symbol":
            return i
    return None


def _find_company_column_index(headers: list[str]) -> int | None:
    """Return index of 'Company' column."""
    for i, h in enumerate(headers):
        if str(h).strip().lower() == "company":
            return i
    return None


def scrape_earnings_calendar(
    url: str = DEFAULT_URL,
    timeout: int = 30,
    retries: int = 3,
    delay_between_retries: float = 2.0,
) -> list[dict[str, Any]]:
    """
    Scrape the Kiplinger earnings calendar and return a list of events.

    Each event is a dict: ticker, company, date (YYYY-MM-DD or weekday), session (before_open | after_close).
    """
    events: list[dict[str, Any]] = []
    last_date = ""
    current_session = "before_open"

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
    for attempt in range(retries):
        try:
            resp = requests.get(url, timeout=timeout, headers=headers)
            resp.raise_for_status()
            resp.encoding = resp.encoding or "utf-8"
            break
        except (requests.RequestException, requests.Timeout) as e:
            if attempt == retries - 1:
                raise RuntimeError(f"Failed to fetch {url} after {retries} attempts") from e
            time.sleep(delay_between_retries)

    soup = BeautifulSoup(resp.text, "html.parser")
    year = 2026  # can be parsed from page title if needed

    # Find main content: try article, main, or body
    main = soup.find("article") or soup.find("main") or soup.find("body")
    if not main:
        main = soup

    def _session_and_is_calendar(table_elem) -> tuple[str, bool]:
        """
        Determine session from content before this table: caption, previous siblings, or parent.
        Calendar table = matching block has (earnings or report) for before_open; always True for after_close.
        """
        session = current_session
        # Check table caption first
        cap = table_elem.find("caption")
        if cap:
            text = cap.get_text(separator=" ", strip=True)
            has_calendar = bool(CALENDAR_HEADER.search(text))
            if SECTION_AFTER_CLOSE.search(text):
                return ("after_close", True)
            if SECTION_BEFORE_OPEN.search(text):
                return ("before_open", has_calendar)
        node = table_elem
        for _ in range(30):
            prev = node.find_previous_sibling()
            while prev:
                if prev.name == "table":
                    prev = prev.find_previous_sibling()
                    continue
                text = prev.get_text(separator=" ", strip=True)
                has_calendar = bool(CALENDAR_HEADER.search(text))
                if SECTION_AFTER_CLOSE.search(text):
                    return ("after_close", True)
                if SECTION_BEFORE_OPEN.search(text):
                    return ("before_open", has_calendar)
                prev = prev.find_previous_sibling()
            # Check parent text only when short (heading may be inside same container)
            if node.parent and node.parent != main:
                parent_text = node.parent.get_text(separator=" ", strip=True)
                if 20 <= len(parent_text) <= 200:
                    if SECTION_AFTER_CLOSE.search(parent_text):
                        return ("after_close", True)
                    if SECTION_BEFORE_OPEN.search(parent_text):
                        return ("before_open", bool(CALENDAR_HEADER.search(parent_text)))
            node = node.parent
            if node is None or node == main:
                break
        return (session, False)

    # Build list of (date, session, table) by walking in document order.
    # First pass: update last_date and current_session from headings/short labels.
    section_or_table_tags = ["h2", "h3", "h4", "h5", "h6", "p", "div", "strong", "caption", "table"]
    for elem in main.find_all(section_or_table_tags):
        if elem.name == "table":
            table_session, is_calendar = _session_and_is_calendar(elem)
            if not is_calendar:
                continue
            headers: list[str] = []
            thead = elem.find("thead")
            if thead:
                header_row = thead.find("tr")
                if header_row:
                    headers = [th.get_text(strip=True) for th in header_row.find_all(["th", "td"])]
            if not headers:
                first_row = elem.find("tr")
                if first_row:
                    headers = [th.get_text(strip=True) for th in first_row.find_all(["th", "td"])]

            sym_idx = _find_symbol_column_index(headers)
            company_idx = _find_company_column_index(headers)
            if sym_idx is None:
                continue

            # Collect rows from all tbody elements (some tables have multiple tbody sections)
            tbody_list = elem.find_all("tbody")
            if tbody_list:
                tr_list = []
                for t in tbody_list:
                    tr_list.extend(t.find_all("tr"))
            else:
                tr_list = elem.find_all("tr")
            # Only exclude trivially small tables (spotlights or stray blocks)
            if len(tr_list) < 3:
                continue
            for tr in tr_list:
                cells = tr.find_all(["td", "th"])
                if not cells:
                    continue
                cell_texts = [c.get_text(strip=True) for c in cells]
                if len(cell_texts) <= sym_idx:
                    continue
                symbol = cell_texts[sym_idx].strip()
                if not symbol or len(symbol) > 10 or symbol.lower() == "symbol":
                    continue
                company = ""
                if company_idx is not None and len(cell_texts) > company_idx:
                    company = cell_texts[company_idx].strip()
                events.append({
                    "ticker": symbol,
                    "company": company or symbol,
                    "date": last_date or "TBD",
                    "session": table_session,
                })
            continue

        text = elem.get_text(separator=" ", strip=True)
        if not text:
            continue
        is_heading = elem.name in ("h2", "h3", "h4", "h5", "h6")
        is_short_label = len(text) <= 120
        # Extract tickers from prose (before/after tables) and add as before_open for current date
        if elem.name in ("p", "div") and 50 <= len(text) <= 4000 and last_date and CALENDAR_HEADER.search(text):
            for t in _extract_tickers_from_text(text):
                events.append({
                    "ticker": t,
                    "company": t,
                    "date": last_date,
                    "session": "before_open",
                })
        if not (is_heading or is_short_label):
            continue
        day_match = DAY_HEADER_PATTERN.search(text)
        if day_match:
            day_name, month, day = day_match.group(1), day_match.group(2), day_match.group(3)
            last_date = _parse_date_from_day_header(day_name, month, day, year)
        if SECTION_AFTER_CLOSE.search(text):
            current_session = "after_close"
        elif SECTION_BEFORE_OPEN.search(text):
            current_session = "before_open"

    # Deduplicate by (ticker, date, session); keep first occurrence
    seen: set[tuple[str, str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for e in events:
        key = (e["ticker"].strip().upper(), e.get("date", ""), e.get("session", ""))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(e)
    return deduped


def to_raw_text(events: list[dict[str, Any]]) -> str:
    """
    Convert scraped events to a single raw text blob for the Ticker Extractor GEM.
    Format: one line per event with ticker, company, date.
    """
    lines = []
    for e in events:
        lines.append(f"{e['ticker']}\t{e.get('company', '')}\t{e.get('date', '')}")
    return "\n".join(lines) if lines else ""
