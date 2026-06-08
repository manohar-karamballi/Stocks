"""
Stock Rules Analyzer GEM.
Evaluates one ticker per model call against the scoring rubric and returns rule-level scores.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from src.config_loader import PROJECT_ROOT, get_prompt_template
from src.gemini_client import generate

logger = logging.getLogger(__name__)


def _load_prompt_template(prompt_path: str | None, name: str) -> str:
    """Load prompt from config path or config/prompts/{name}.txt."""
    if prompt_path:
        root = Path(__file__).resolve().parent.parent.parent
        path = root / prompt_path if not Path(prompt_path).is_absolute() else Path(prompt_path)
        if path.exists():
            return path.read_text(encoding="utf-8")
    return get_prompt_template(name)


def _load_scoring_rubric() -> str:
    """
    Load scoring rubric + rules (reference knowledge) from config/prompts/scoring_rubric.txt.
    This file is intended to be edited by the user.
    """
    path = PROJECT_ROOT / "config" / "prompts" / "scoring_rubric.txt"
    if not path.exists():
        logger.warning("scoring_rubric.txt not found at %s; using empty rubric.", path)
        return ""
    return path.read_text(encoding="utf-8")


def evaluate_rules_for_ticker(
    ticker: str,
    config: dict | None = None,
) -> dict[str, Any]:
    """
    Evaluate one ticker against the rules in scoring_rubric.txt.

    Returns a dict with:
      - ticker: str (uppercase)
      - rules: {rule_id: score}
      - total_score: float
      - rule_ids: list[str]  # key order from the model response (stable for columns)
    """
    sym = str(ticker).strip().upper()
    if not sym:
        return {"ticker": "", "rules": {}, "total_score": 0.0, "rule_ids": []}

    config = config or {}
    gemini_cfg = config.get("gemini", {})
    analyzer_cfg = gemini_cfg.get("stock_analyzer", {})
    prompt_path_cfg = analyzer_cfg.get("prompt_path")

    prompt_template = _load_prompt_template(prompt_path_cfg, "stock_analyzer")
    scoring_rubric = _load_scoring_rubric()

    prompt = (
        prompt_template.replace("{{scoring_rubric}}", scoring_rubric).replace("{{ticker}}", sym)
    )

    logger.debug("Calling stock_analyzer GEM for ticker: %s", sym)
    response = generate(prompt)
    return _parse_single_ticker_response(response, sym)


def _parse_single_ticker_response(response: str, expected_ticker: str) -> dict[str, Any]:
    """
    Parse JSON object for a single ticker.

    Expected shape:
    {
      "ticker": "AAPL",
      "rubric_rule_count": 3,
      "rules": { "Rule1": 1.0, ... },
      "total_score": 2.0,
      "rule_count_matches_rubric": true
    }
    """
    empty: dict[str, Any] = {
        "ticker": expected_ticker,
        "rules": {},
        "total_score": 0.0,
        "rule_ids": [],
    }

    if not response:
        logger.warning("Empty response from stock_analyzer for %s; defaulting scores to 0.", expected_ticker)
        return empty

    text = response.strip()
    code_match = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_match:
        text = code_match.group(1).strip()

    obj_match = re.search(r"\{.*\}", text, re.DOTALL)
    if obj_match:
        text = obj_match.group(0)

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Failed to parse stock_analyzer JSON for %s; defaulting scores to 0.", expected_ticker)
        return empty

    if not isinstance(data, dict):
        logger.warning("Stock analyzer response is not a JSON object for %s.", expected_ticker)
        return empty

    resp_ticker = data.get("ticker", "")
    if isinstance(resp_ticker, str) and resp_ticker.strip().upper() != expected_ticker:
        logger.warning(
            "Ticker mismatch in response: expected %s, got %r.",
            expected_ticker,
            resp_ticker,
        )

    rules_raw = data.get("rules")
    if not isinstance(rules_raw, dict):
        rules_raw = {}

    rules: dict[str, float] = {}
    rule_ids: list[str] = []
    for rid, val in rules_raw.items():
        if not isinstance(rid, str):
            continue
        try:
            rules[rid] = float(val)
        except (TypeError, ValueError):
            rules[rid] = 0.0
        rule_ids.append(rid)

    total_val = data.get("total_score")
    if total_val is None:
        total_score = sum(rules.values())
    else:
        try:
            total_score = float(total_val)
        except (TypeError, ValueError):
            total_score = sum(rules.values())

    rubric_n = data.get("rubric_rule_count")
    match_flag = data.get("rule_count_matches_rubric")
    if rubric_n is not None:
        try:
            rn = int(rubric_n)
            if len(rules) != rn:
                logger.warning(
                    "Rule count mismatch for %s: len(rules)=%d vs rubric_rule_count=%d.",
                    expected_ticker,
                    len(rules),
                    rn,
                )
        except (TypeError, ValueError):
            pass
    if match_flag is False:
        logger.warning(
            "Model reported rule_count_matches_rubric=false for ticker %s.",
            expected_ticker,
        )
    elif match_flag is True and rubric_n is not None:
        try:
            if len(rules) != int(rubric_n):
                logger.warning(
                    "rule_count_matches_rubric true but len(rules) != rubric_rule_count for %s.",
                    expected_ticker,
                )
        except (TypeError, ValueError):
            pass

    return {
        "ticker": expected_ticker,
        "rules": rules,
        "total_score": total_score,
        "rule_ids": rule_ids,
    }
