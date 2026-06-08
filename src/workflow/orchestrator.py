"""
Orchestrator: runs the workflow.

Workflow:
- Reads tickers from Excel produced by run_scraper.py (data/<week>_tickers.xlsx, sheet "Ticker list").
- The second sheet contains a single cell with all tickers as a comma-separated string.
- Evaluates each ticker sequentially via the Stock Rules Analyzer GEM (one ticker per model call; rules + scoring rubric from config files).
- Writes an analysis Excel (ticker vs. rules matrix) and a filtered "Candidates" sheet for human review.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from openpyxl import Workbook, load_workbook

from src.config_loader import PROJECT_ROOT, get_config
from src.gems import evaluate_rules_for_ticker

logger = logging.getLogger(__name__)

DATA_DIR = PROJECT_ROOT / "data"


def _resolve_tickers_xlsx_path(workflow_cfg: dict) -> Path | None:
    """
    Return path to tickers Excel.
    Uses tickers_excel_path from config or latest data/*.xlsx.
    """
    explicit = workflow_cfg.get("tickers_excel_path")
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        if p.exists():
            return p
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(
        DATA_DIR.glob("*.xlsx"),
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    return files[0] if files else None


def _read_tickers_from_excel(path: Path) -> list[str]:
    """
    Read tickers from Excel.

    Expects:
    - File like data/<week>_tickers.xlsx produced by run_scraper.py.
    - A sheet named "Ticker list" whose cell A1 contains a comma-separated list of tickers.
    """
    wb = load_workbook(path, read_only=True)
    ws = None
    if "Ticker list" in wb.sheetnames:
        ws = wb["Ticker list"]
    elif len(wb.worksheets) > 1:
        ws = wb.worksheets[1]
    else:
        ws = wb.active

    cell_value = ws["A1"].value if ws["A1"].value is not None else ""
    if not isinstance(cell_value, str):
        cell_value = str(cell_value or "")

    raw_tickers = [part.strip() for part in cell_value.split(",") if part.strip()]
    # Normalize and de-duplicate while preserving order
    seen: set[str] = set()
    tickers: list[str] = []
    for t in raw_tickers:
        sym = t.upper()
        if sym and sym not in seen:
            seen.add(sym)
            tickers.append(sym)
    return tickers


def _label_from_data_path(path: Path) -> str:
    """
    Extract label from a data file path.

    With the new naming, the label is just the filename stem, e.g.:
    data/kiplinger_2026-03-04.xlsx -> kiplinger_2026-03-04.
    """
    return path.stem


def run_workflow(
    config_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    save_intermediate: bool | None = None,
    tickers_excel_path: str | Path | None = None,
) -> Path:
    """
    Run the workflow:
    - Read tickers from Excel (Ticker list tab, comma-separated in A1).
    - For each ticker, call Stock Rules Analyzer once (rules + scoring rubric).
    - Write analysis Excel (ticker vs. rules matrix) and "Candidates" sheet filtered by score.

    Returns path to the analysis Excel.
    """
    config = get_config()
    workflow_cfg = config.get("workflow", {})
    gemini_cfg = config.get("gemini", {}) or {}
    analyzer_cfg = gemini_cfg.get("stock_analyzer", {}) or {}
    delay = float(analyzer_cfg.get("delay_between_calls_seconds", 0) or 0)
    out_dir = Path(output_dir or workflow_cfg.get("output_dir", "output"))
    if not out_dir.is_absolute():
        out_dir = PROJECT_ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if tickers_excel_path:
        xlsx_path = Path(tickers_excel_path)
        if not xlsx_path.is_absolute():
            xlsx_path = PROJECT_ROOT / xlsx_path
    else:
        xlsx_path = _resolve_tickers_xlsx_path(workflow_cfg)
    if not xlsx_path:
        logger.warning("No tickers Excel found in data/. Run run_scraper.py first (offline step).")
        out_path = out_dir / "tickerweek_analysis_empty.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Analysis"
        ws.append(["ticker", "total_score"])
        wb.save(out_path)
        logger.info("Created empty analysis output: %s", out_path)
        return out_path

    tickers = _read_tickers_from_excel(xlsx_path)
    if not tickers:
        logger.warning("No tickers found in Excel. Creating empty output.")
        label = _label_from_data_path(xlsx_path)
        out_path = out_dir / f"{label}.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Analysis"
        ws.append(["ticker", "total_score"])
        wb.save(out_path)
        return out_path

    label = _label_from_data_path(xlsx_path)
    out_path = out_dir / f"{label}.xlsx"

    all_rows: list[dict] = []
    all_rule_ids: list[str] = []

    for i, sym in enumerate(tickers):
        if i > 0 and delay > 0:
            time.sleep(delay)
        logger.info("Evaluating ticker %d/%d: %s ...", i + 1, len(tickers), sym)
        result = evaluate_rules_for_ticker(sym, config)
        rules = result.get("rules") or {}
        total_score = result.get("total_score", 0.0)
        rule_ids = result.get("rule_ids") or []
        if not rule_ids and rules:
            rule_ids = list(rules.keys())

        if rule_ids and not all_rule_ids:
            all_rule_ids = list(rule_ids)
        elif rule_ids and all_rule_ids and rule_ids != all_rule_ids:
            merged: list[str] = list(all_rule_ids)
            for rid in rule_ids:
                if rid not in merged:
                    merged.append(rid)
            all_rule_ids = merged

        all_rows.append(
            {
                "ticker": str(result.get("ticker", sym)).strip().upper(),
                "rules": rules,
                "total_score": float(total_score) if isinstance(total_score, (int, float)) else 0.0,
            }
        )

    # If we still don't know rule ids (e.g. empty rubric/response), infer from rows
    if not all_rule_ids:
        keys: list[str] = []
        for row in all_rows:
            for rid in row.get("rules", {}).keys():
                if rid not in keys:
                    keys.append(rid)
        all_rule_ids = keys

    # Sort rows by total_score descending
    all_rows.sort(key=lambda r: r.get("total_score", 0.0), reverse=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "Analysis"
    headers = ["ticker"] + all_rule_ids + ["total_score"]
    ws.append(headers)
    for row in all_rows:
        rules = row.get("rules", {}) or {}
        ws.append(
            [row.get("ticker", "")]
            + [rules.get(rid, 0.0) for rid in all_rule_ids]
            + [row.get("total_score", 0.0)]
        )

    # Create Candidates sheet with rows where total_score > threshold (default 6)
    threshold = float(workflow_cfg.get("score_threshold", 6))
    candidates = [r for r in all_rows if r.get("total_score", 0.0) > threshold]

    if candidates:
        ws_cand = wb.create_sheet("Candidates")
        ws_cand.append(headers)
        for row in candidates:
            rules = row.get("rules", {}) or {}
            ws_cand.append(
                [row.get("ticker", "")]
                + [rules.get(rid, 0.0) for rid in all_rule_ids]
                + [row.get("total_score", 0.0)]
            )

    wb.save(out_path)
    logger.info(
        "Wrote %s (%d rows in Analysis, %d rows in Candidates, threshold=%.2f)",
        out_path,
        len(all_rows),
        len(candidates),
        threshold,
    )
    return out_path

