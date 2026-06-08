"""
Shared LLM client for all GEMs — routes via genai_llm_kit (Gemini + Groq).

Model selection comes from saved UI preferences (~/.cache/stocks/ui_preferences.json)
or the Stocks default (gemini:gemma-4-31b-it).
"""

from __future__ import annotations

from typing import Any

from genai_llm_kit.client import configure_client, generate as kit_generate
from genai_llm_kit.client import generate_with_tools as kit_generate_with_tools

# Configure for Stocks on import; Streamlit UI may call configure_client again with key overrides.
configure_client("stocks")


def generate(prompt: str, model_id: str | None = None) -> str:
    """Send a single text prompt to the active LLM and return response text."""
    return kit_generate(prompt, model_id=model_id)


def generate_with_tools(
    prompt: str,
    model_id: str | None = None,
    *,
    tools: list[Any] | None = None,
    temperature: float = 0.35,
    max_output_tokens: int = 8192,
) -> str:
    """Gemini generate with optional tools (e.g. Google Search for episodal digest)."""
    return kit_generate_with_tools(
        prompt,
        model_id=model_id,
        tools=tools,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
    )
