"""
VinAni Stock Analyzer GEM.
Evaluates each shortlisted ticker and returns probability of stock price spike after earnings.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from src.config_loader import get_prompt_template
from src.gemini_client import generate


def analyze_tickers(tickers: list[dict], config: dict | None = None) -> list[dict]:
    """
    For each ticker, call VinAni GEM and get spike probability (0-1) and optional summary.
    Returns list of dicts: [{"ticker": "SYMBOL", "spike_probability": 0.72, "summary": "..."}, ...]
    """
    config = config or {}
    gemini_cfg = config.get("gemini", {})
    analyzer_cfg = gemini_cfg.get("vinani_analyzer", {})
    delay = float(analyzer_cfg.get("delay_between_calls_seconds", 0.5))
    prompt_path_cfg = analyzer_cfg.get("prompt_path")

    prompt_template = _load_prompt_template(prompt_path_cfg, "vinani_analyzer")
    results = []
    for t in tickers:
        ticker = t.get("ticker", "")
        date = t.get("date", "")
        company = t.get("company", "") or ticker
        prompt = (
            prompt_template.replace("{{ticker}}", ticker)
            .replace("{{date}}", date)
            .replace("{{company}}", company)
        )
        response = generate(prompt)
        parsed = _parse_analyzer_response(response, ticker)
        parsed["date"] = date
        parsed["company"] = company
        parsed["score"] = t.get("score", 0)
        results.append(parsed)
        time.sleep(delay)
    return results


def _load_prompt_template(prompt_path: str | None, name: str) -> str:
    """Load prompt from config path or config/prompts/{name}.txt."""
    if prompt_path:
        root = Path(__file__).resolve().parent.parent.parent
        path = root / prompt_path if not Path(prompt_path).is_absolute() else Path(prompt_path)
        if path.exists():
            return path.read_text(encoding="utf-8")
    return get_prompt_template(name)


def _parse_analyzer_response(response: str, default_ticker: str) -> dict:
    """Parse JSON object with ticker, spike_probability, summary."""
    out = {"ticker": default_ticker, "spike_probability": 0.0, "summary": ""}
    text = response.strip()
    code_match = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_match:
        text = code_match.group(1).strip()
    obj_match = re.search(r"\{[^{}]*\"spike_probability\"[^{}]*\}", text)
    if not obj_match:
        obj_match = re.search(r"\{.*?\}", text, re.DOTALL)
    if obj_match:
        try:
            data = json.loads(obj_match.group(0))
            out["ticker"] = data.get("ticker", default_ticker)
            prob = data.get("spike_probability", 0)
            try:
                out["spike_probability"] = float(prob)
            except (TypeError, ValueError):
                out["spike_probability"] = 0.0
            out["spike_probability"] = max(0.0, min(1.0, out["spike_probability"]))
            out["summary"] = str(data.get("summary", "") or "").strip()
        except json.JSONDecodeError:
            pass
    return out
