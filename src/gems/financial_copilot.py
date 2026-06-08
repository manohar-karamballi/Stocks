"""
Financial Copilot GEM.
Evaluates tickers against rules from Google Keep notes and returns evaluation rows with total_score.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from src.config_loader import load_yaml, PROJECT_ROOT
from src.gemini_client import generate


def evaluate_tickers_batch(
    tickers: list[dict],
    config: dict | None = None,
) -> list[dict]:
    """
    Evaluate a batch of up to 10 tickers using the Financial Copilot GEM.
    GEM uses rules from the user's Google Keep notes.
    Returns list of dicts with ticker, company, date, session, total_score (and any extra columns from GEM).
    """
    config = config or {}
    gemini_cfg = config.get("gemini", {})
    copilot_cfg = gemini_cfg.get("financial_copilot", {})
    prompt_path_cfg = copilot_cfg.get("prompt_path")

    tickers_text = _format_tickers_for_prompt(tickers)
    prompt_template = _load_prompt_template(prompt_path_cfg, "financial_copilot")
    prompt = prompt_template.replace("{{tickers}}", tickers_text)

    response = generate(prompt)
    return _parse_csv_evaluation_response(response, tickers)


def _parse_csv_evaluation_response(response: str, tickers: list[dict]) -> list[dict]:
    """Parse CSV response from Financial Copilot; return list of dicts with total_score."""
    result = []
    text = response.strip()
    code_match = re.search(r"```(?:csv)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_match:
        text = code_match.group(1).strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return result
    try:
        reader = csv.DictReader(io.StringIO("\n".join(lines)))
        for row in reader:
            ticker = (row.get("ticker") or "").strip()
            total = row.get("total_score", "0")
            try:
                total_score = int(round(float(total)))
            except (TypeError, ValueError):
                total_score = 0
            total_score = max(0, min(10, total_score))
            result.append({
                "ticker": ticker,
                "company": row.get("company", "").strip(),
                "date": row.get("date", "").strip(),
                "session": row.get("session", "").strip(),
                "total_score": total_score,
                **{k: v for k, v in row.items() if k not in ("ticker", "company", "date", "session", "total_score")},
            })
    except Exception:
        pass
    return result


def score_tickers(
    tickers: list[dict],
    manifest_path: str,
    config: dict | None = None,
) -> list[dict]:
    """
    Score each ticker using the Financial Copilot GEM and the rules manifest.
    Returns list of dicts: [{"ticker": "SYMBOL", "score": N}, ...]
    """
    config = config or {}
    gemini_cfg = config.get("gemini", {})
    copilot_cfg = gemini_cfg.get("financial_copilot", {})
    prompt_path_cfg = copilot_cfg.get("prompt_path")

    path = Path(manifest_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / manifest_path
    manifest_content = path.read_text(encoding="utf-8") if path.exists() else ""
    manifest_data = load_yaml(path) if path.exists() else {}
    manifest_text = manifest_content if manifest_content else json.dumps(manifest_data, indent=2)

    tickers_text = _format_tickers_for_prompt(tickers)

    prompt_template = _load_prompt_template(prompt_path_cfg, "financial_copilot")
    prompt = (
        prompt_template.replace("{{manifest}}", manifest_text)
        .replace("{{tickers}}", tickers_text)
    )

    response = generate(prompt)
    return _parse_scores_response(response, tickers)


def _format_tickers_for_prompt(tickers: list[dict]) -> str:
    """Format ticker list as text for the prompt."""
    lines = []
    for t in tickers:
        ticker = t.get("ticker", "")
        date = t.get("date", "")
        company = t.get("company", "")
        if date or company:
            lines.append(f"  - {ticker}  ({company})  date: {date}")
        else:
            lines.append(f"  - {ticker}")
    return "\n".join(lines) if lines else "  (none)"


def _load_prompt_template(prompt_path: str | None, name: str) -> str:
    """Load prompt from config path or config/prompts/{name}.txt."""
    from src.config_loader import get_prompt_template

    if prompt_path:
        root = Path(__file__).resolve().parent.parent.parent
        path = root / prompt_path if not Path(prompt_path).is_absolute() else Path(prompt_path)
        if path.exists():
            return path.read_text(encoding="utf-8")
    return get_prompt_template(name)


def _parse_scores_response(response: str, tickers: list[dict]) -> list[dict]:
    """Parse JSON array of {ticker, score} from response; match to input tickers."""
    result = []
    text = response.strip()
    # Extract JSON from markdown code block if present
    code_match = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_match:
        text = code_match.group(1).strip()
    # Find JSON array (allow newlines inside)
    array_match = re.search(r"\[\s*\{.*\}\s*\]", text, re.DOTALL)
    if array_match:
        text = array_match.group(0)
    try:
        data = json.loads(text)
        if isinstance(data, list):
            ticker_to_score = {str(item.get("ticker", "")).strip().upper(): item.get("score", 0) for item in data if isinstance(item, dict)}
        else:
            ticker_to_score = {}
    except json.JSONDecodeError:
        ticker_to_score = {}

    for t in tickers:
        sym = (t.get("ticker") or "").strip().upper()
        score = ticker_to_score.get(sym)
        if score is None:
            for key in ticker_to_score:
                if key.upper() == sym:
                    score = ticker_to_score[key]
                    break
        if score is None:
            score = 0
        try:
            score = int(round(float(score)))
        except (TypeError, ValueError):
            score = 0
        score = max(0, min(10, score))
        result.append({"ticker": t.get("ticker", sym), "score": score, "date": t.get("date", ""), "company": t.get("company", "")})
    return result
