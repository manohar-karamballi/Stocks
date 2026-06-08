"""
Stock Ticker Extractor GEM.
Takes raw text and extracts stock tickers (and dates) via Gemini; returns list of dicts.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from src.config_loader import get_prompt_template
from src.gemini_client import generate


def extract_tickers(raw_text: str, config: dict | None = None) -> list[dict]:
    """
    Extract tickers (and company, date) from raw text using the Ticker Extractor GEM.
    Returns list of dicts: [{"ticker": "SYMBOL", "company": "...", "date": "..."}, ...]
    """
    config = config or {}
    gemini_cfg = config.get("gemini", {})
    extractor_cfg = gemini_cfg.get("ticker_extractor", {})
    prompt_path = extractor_cfg.get("prompt_path")
    if prompt_path:
        root = Path(__file__).resolve().parent.parent.parent
        path = root / prompt_path if not Path(prompt_path).is_absolute() else Path(prompt_path)
        prompt_template = path.read_text(encoding="utf-8") if path.exists() else get_prompt_template("ticker_extractor")
    else:
        prompt_template = get_prompt_template("ticker_extractor")

    prompt = prompt_template.replace("{{raw_text}}", raw_text)
    response = generate(prompt)
    return _parse_csv_response(response)


def _parse_csv_response(response: str) -> list[dict]:
    """Parse Gemini response as CSV; return list of dicts with ticker, company, date."""
    result = []
    # Extract CSV from response (model might wrap in markdown code block)
    text = response.strip()
    code_match = re.search(r"```(?:csv)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_match:
        text = code_match.group(1).strip()
    # Find first line that looks like a header (ticker, company, date or similar)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return result
    try:
        reader = csv.DictReader(io.StringIO("\n".join(lines)))
        for row in reader:
            ticker = (row.get("ticker") or row.get("Symbol") or "").strip()
            if not ticker:
                continue
            result.append({
                "ticker": ticker,
                "company": (row.get("company") or row.get("Company") or ticker).strip(),
                "date": (row.get("date") or row.get("Date") or "").strip() or "TBD",
            })
    except Exception:
        # Fallback: line-by-line ticker,date or ticker\tdate
        for line in lines:
            if line.lower().startswith("ticker"):
                continue
            parts = [p.strip() for p in re.split(r"[\t,]", line, maxsplit=2)]
            if parts and parts[0]:
                result.append({
                    "ticker": parts[0],
                    "company": parts[1] if len(parts) > 1 else parts[0],
                    "date": parts[2] if len(parts) > 2 else "TBD",
                })
    return result
