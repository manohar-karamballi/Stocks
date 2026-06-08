"""Streamlit LLM model picker — mirrors Doc Builder control pane for Stocks."""

from __future__ import annotations

import streamlit as st
from genai_llm_kit.client import active_model_spec, configure_client
from genai_llm_kit.model_catalog import FREE_MODELS, get_model_spec_or_default
from genai_llm_kit.model_catalog import app_default_model_id
from genai_llm_kit.preferences import (
    default_llm_model_id,
    preferences_path,
    save_llm_model_id,
    saved_llm_model_id,
)
from genai_llm_kit.rate_limit import (
    apply_model_rate_limits,
    format_rate_limit_usage_line,
    get_rate_limiter,
)

APP = "stocks"


def _selected_model_spec():
    valid_ids = {m.id for m in FREE_MODELS}
    model_id = str(st.session_state.get("llm_model_select") or default_llm_model_id(APP))
    if model_id not in valid_ids:
        model_id = default_llm_model_id(APP)
    default_id = app_default_model_id(APP)
    return get_model_spec_or_default(model_id, default_id=default_id)


def sync_llm_model_from_prefs() -> None:
    """Load saved model from disk; skip overwrite on rerun right after dropdown change."""
    saved = default_llm_model_id(APP)
    if st.session_state.pop("_llm_user_picked", False):
        spec = get_model_spec_or_default(saved, default_id=app_default_model_id(APP))
        apply_model_rate_limits(spec)
        configure_client(
            APP,
            gemini_key=str(st.session_state.get("gemini_key_input") or ""),
            groq_key=str(st.session_state.get("groq_key_input") or ""),
        )
        return
    st.session_state.llm_model_select = saved
    spec = get_model_spec_or_default(saved, default_id=app_default_model_id(APP))
    apply_model_rate_limits(spec)
    configure_client(
        APP,
        gemini_key=str(st.session_state.get("gemini_key_input") or ""),
        groq_key=str(st.session_state.get("groq_key_input") or ""),
    )


def _persist_llm_model_selection() -> None:
    model_id = str(st.session_state.get("llm_model_select") or default_llm_model_id(APP))
    save_llm_model_id(APP, model_id)
    spec = _selected_model_spec()
    apply_model_rate_limits(spec)
    st.session_state.llm_model_select = spec.id
    configure_client(
        APP,
        gemini_key=str(st.session_state.get("gemini_key_input") or ""),
        groq_key=str(st.session_state.get("groq_key_input") or ""),
    )


def on_llm_model_select_changed() -> None:
    st.session_state._llm_user_picked = True
    _persist_llm_model_selection()


def active_llm_status_line() -> str:
    spec = _selected_model_spec()
    provider = "Groq" if spec.provider == "groq" else "Gemini"
    return f"**{spec.label}** ({provider} · `{spec.model_id}`) · {spec.limits_summary()}"


def rate_limit_usage_snapshot() -> dict:
    spec = _selected_model_spec()
    apply_model_rate_limits(spec)
    return get_rate_limiter().usage_snapshot()


def render_llm_sidebar() -> None:
    """Model picker + active model banner in the sidebar."""
    sync_llm_model_from_prefs()

    st.markdown("### LLM model")
    st.selectbox(
        "LLM model (free tier)",
        options=[m.id for m in FREE_MODELS],
        format_func=lambda mid: get_model_spec_or_default(
            mid, default_id=app_default_model_id(APP)
        ).selectbox_label(),
        key="llm_model_select",
        on_change=on_llm_model_select_changed,
        help="Saved automatically. Rate limits are typical free-tier caps.",
    )

    spec = _selected_model_spec()
    if spec.provider == "groq":
        st.warning(
            "Groq is selected: episodal digest **AI reasons** are skipped "
            "(Google Search requires Gemini)."
        )

    st.info(f"**Active model:** {active_llm_status_line()}")
    pref_path = preferences_path(APP)
    st.caption(f"Saved to `{pref_path}` · file: `{saved_llm_model_id(APP) or spec.id}`")
    st.caption(
        f"Enforced min gap **{spec.effective_min_interval_s():.1f}s** "
        f"(~{spec.rps_approx:.2f} RPS)."
    )
    st.caption(format_rate_limit_usage_line(rate_limit_usage_snapshot(), app_label="Stocks"))

    if spec.notes:
        st.caption(spec.notes)

    st.text_input(
        "Gemini API key",
        type="password",
        key="gemini_key_input",
        help="Or set GEMINI_API_KEY / GOOGLE_API_KEY in .env (GOOGLE wins).",
    )
    st.text_input(
        "Groq API key",
        type="password",
        key="groq_key_input",
        help="Or set GROQ_API_KEY in .env.",
    )
