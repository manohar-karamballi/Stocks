"""
Load configuration from YAML files and environment.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

# Project root (parent of src/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_yaml(path: Path | str) -> dict:
    """Load a YAML file and return the parsed dict."""
    path = Path(path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def get_gemini_api_key() -> str:
    """Get Gemini API key from environment (GOOGLE_API_KEY wins over GEMINI_API_KEY)."""
    from genai_llm_kit.env_keys import api_key_from_env

    key = api_key_from_env()
    if not key:
        raise ValueError(
            "GEMINI_API_KEY or GOOGLE_API_KEY is not set. "
            "Copy .env.example to .env and add your API key."
        )
    return key


def get_config() -> dict:
    """
    Load full config: workflow, scraper, gemini, and env.
    Merges into a single dict with keys: workflow, scraper, gemini.
    """
    workflow = load_yaml(PROJECT_ROOT / "config" / "workflow.yaml")
    scraper = load_yaml(PROJECT_ROOT / "config" / "scraper.yaml")
    gemini = load_yaml(PROJECT_ROOT / "config" / "gemini.yaml")
    return {
        "workflow": workflow,
        "scraper": scraper,
        "gemini": gemini,
        "project_root": PROJECT_ROOT,
    }


def get_prompt_template(name: str) -> str:
    """Load a prompt template from config/prompts/ by name (e.g. ticker_extractor)."""
    path = PROJECT_ROOT / "config" / "prompts" / f"{name}.txt"
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")
