"""
Nasdaq earnings calendar scraper.

Scrapes the Nasdaq earnings calendar API for tickers and announcement dates.
"""

from __future__ import annotations

import datetime as _dt
import time
from typing import Any, Iterable

import requests


DEFAULT_NASDAQ_URL = "https://api.nasdaq.com/api/calendar/earnings"


def _safe_get(row: dict[str, Any], keys: Iterable[str]) -> str:
    """Return first non-empty value for any of the given keys in a row."""
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return str(row[k]).strip()
    return ""


def _session_from_report_time(value: str | None) -> str:
    """
    Map Nasdaq's report time text to session label.

    If we can't confidently determine the timing (e.g. only icons on the site),
    we return an empty string, as requested.
    """
    if not value:
        return ""
    text = str(value).strip().lower()
    if not text:
        return ""

    # Common patterns (defensive against wording changes)
    if "before" in text or "pre-market" in text or "pre market" in text:
        if "open" in text or "market" in text:
            return "before_open"
    if "after" in text or "post-market" in text or "post market" in text:
        if "close" in text or "market" in text:
            return "after_close"

    # Text like "time not supplied" or anything ambiguous
    return ""


def _extract_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Extract the list of earnings rows from Nasdaq's JSON payload.

    The exact JSON structure can change, so we probe a few likely shapes
    to keep this scraper reasonably robust.
    """
    if not isinstance(payload, dict):
        return []

    data = payload.get("data") or payload

    # Old pattern: {"data": {"calendar": {"rows": [...]}}}
    calendar = data.get("calendar") if isinstance(data, dict) else None
    if isinstance(calendar, dict):
        rows = calendar.get("rows") or calendar.get("data") or calendar.get("items")
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]

    # Fallbacks: look for top-level "rows" / "items"
    for key in ("rows", "items", "data"):
        val = data.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]

    return []


def scrape_earnings_calendar_nasdaq(
    date: str,
    base_url: str = DEFAULT_NASDAQ_URL,
    timeout: int = 30,
    retries: int = 3,
    delay_between_retries: float = 2.0,
) -> list[dict[str, Any]]:
    """
    Scrape Nasdaq earnings calendar for a single date.

    Returns list of dicts with keys: ticker, company, date (YYYY-MM-DD), session.
    """
    # Validate/normalize date
    try:
        d = _dt.datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as e:
        raise ValueError(f"Invalid date format for Nasdaq scraper: {date!r}. Expected YYYY-MM-DD.") from e
    date_str = d.isoformat()

    params = {"date": date_str}
    headers = {
        # Nasdaq's APIs are more friendly to browser-like user agents
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/market-activity/earnings",
    }

    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(base_url, params=params, headers=headers, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            rows = _extract_rows(payload)
            events: list[dict[str, Any]] = []
            for row in rows:
                symbol = _safe_get(row, ["symbol", "ticker", "rootSymbol", "s"])
                if not symbol:
                    continue
                company = _safe_get(row, ["companyName", "companyname", "company", "name", "n"]) or symbol
                report_time = _safe_get(row, ["reportTime", "reporttime", "time", "t"])
                session = _session_from_report_time(report_time)
                events.append(
                    {
                        "ticker": symbol.strip().upper(),
                        "company": company,
                        "date": date_str,
                        "session": session,
                    }
                )

            # Deduplicate by (ticker, date, session)
            seen: set[tuple[str, str, str]] = set()
            deduped: list[dict[str, Any]] = []
            for e in events:
                key = (e["ticker"], e["date"], e.get("session", ""))
                if key in seen:
                    continue
                seen.add(key)
                deduped.append(e)
            return deduped
        except (requests.RequestException, ValueError) as e:
            last_exc = e
            if attempt == retries - 1:
                break
            time.sleep(delay_between_retries)

    raise RuntimeError(f"Failed to fetch Nasdaq earnings calendar for {date_str} from {base_url}") from last_exc

