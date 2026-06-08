"""LLM step matrix for Ticker_Analysis (status × step checkboxes)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml

from src.config_loader import PROJECT_ROOT

LlmStep = Literal["vcp", "ep", "vcp_entry", "ep_entry"]

STATUSES: tuple[str, ...] = (
    "Wait_SURGING",
    "Wait_PRICE_FALLING",
    "WAIT_IN_RANGE",
    "Swing lost",
)

STEPS: tuple[LlmStep, ...] = ("vcp", "ep", "vcp_entry", "ep_entry")

STEP_LABELS: dict[LlmStep, str] = {
    "vcp": "VCP happened?",
    "ep": "EP happened?",
    "vcp_entry": "VCP entry?",
    "ep_entry": "Delayed EP entry?",
}

LlmMatrix = dict[str, dict[LlmStep, bool]]

DEFAULT_MATRIX_PATH = PROJECT_ROOT / "config" / "ticker_analysis_llm_matrix.yaml"


def default_matrix() -> LlmMatrix:
    """Conservative default: full LLM for WAIT_IN_RANGE only."""
    base = {step: False for step in STEPS}
    out: LlmMatrix = {}
    for status in STATUSES:
        out[status] = dict(base)
    out["WAIT_IN_RANGE"] = {step: True for step in STEPS}
    return out


def validate_matrix(matrix: LlmMatrix) -> LlmMatrix:
    out: LlmMatrix = {}
    for status in STATUSES:
        row = matrix.get(status)
        if not isinstance(row, dict):
            raise ValueError(f"Matrix missing row for status {status!r}")
        out[status] = {}
        for step in STEPS:
            val = row.get(step, False)
            out[status][step] = bool(val)
    return out


def matrix_step_enabled(matrix: LlmMatrix, status: str, step: LlmStep) -> bool:
    row = matrix.get(status)
    if not row:
        return False
    return bool(row.get(step, False))


def any_step_enabled_for_status(matrix: LlmMatrix, status: str) -> bool:
    return any(matrix_step_enabled(matrix, status, step) for step in STEPS)


def load_matrix(path: Path | None = None) -> LlmMatrix:
    p = path or DEFAULT_MATRIX_PATH
    if not p.is_file():
        return default_matrix()
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return default_matrix()
    return validate_matrix(raw)


def save_matrix(matrix: LlmMatrix, path: Path | None = None) -> Path:
    p = path or DEFAULT_MATRIX_PATH
    validated = validate_matrix(matrix)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        yaml.safe_dump(validated, default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )
    return p
