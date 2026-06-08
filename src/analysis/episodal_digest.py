"""Build plain-text and HTML digest from episodal pivot workbook (post-run email)."""

from __future__ import annotations

import html
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


COL_GAP_CLOSE = "gap_close_pct"
COL_PIVOT = "Potential Episodal Pivot"
COL_SYMBOL = "symbol"
COL_GAP_UP = "gap_up_pct"
COL_YAHOO = "yahoo_symbol"
COL_COMPANY = "company_name"
COL_REASON = "Why up today (AI)"
# Reason column width (3.5× prior defaults: plain 220 chars, HTML cell 360px)
_REASON_PLAIN_MAX_CHARS = int(220 * 3.5)  # 770
_REASON_HTML_MAX_WIDTH_PX = int(360 * 3.5)  # 1260

# Inline styles for HTML email (works in Gmail; no external CSS).
_TABLE_WRAP = 'margin:0 0 1.25em 0;font-family:system-ui,-apple-system,sans-serif;font-size:14px;'
_TABLE = (
    f"border-collapse:collapse;width:100%;max-width:{_REASON_HTML_MAX_WIDTH_PX}px;"
    "box-shadow:0 1px 3px rgba(0,0,0,.12);border-radius:8px;overflow:hidden;"
)
_TH = (
    "background:#4285F4;color:#fff;text-align:left;padding:10px 12px;font-weight:600;"
    "border-bottom:2px solid #1967D2;"
)
_TD = "padding:8px 12px;border-bottom:1px solid #e8eaed;vertical-align:top;"
_TD_ALT = "padding:8px 12px;border-bottom:1px solid #e8eaed;vertical-align:top;background:#f8fbff;"
_TD_REASON = (
    "padding:8px 12px;border-bottom:1px solid #e8eaed;vertical-align:top;"
    f"font-size:12px;line-height:1.4;color:#202124;max-width:{_REASON_HTML_MAX_WIDTH_PX}px;"
)
_TD_REASON_ALT = (
    "padding:8px 12px;border-bottom:1px solid #e8eaed;vertical-align:top;background:#f8fbff;"
    f"font-size:12px;line-height:1.4;color:#202124;max-width:{_REASON_HTML_MAX_WIDTH_PX}px;"
)
_H2 = (
    "color:#1967D2;font-size:16px;margin:1.25em 0 0.5em 0;padding-bottom:6px;"
    "border-bottom:2px solid #4285F4;"
)


def parse_episodal_xlsx_path_from_report_stdout(stdout: str) -> Path | None:
    """Match `Wrote: .../episodal_pivot_....xlsx` from run_episodal_pivot_report.py stdout."""
    for line in (stdout or "").splitlines():
        s = line.strip()
        if s.lower().startswith("wrote:"):
            rest = s.split(":", 1)[1].strip()
            if rest.endswith(".xlsx"):
                p = Path(rest)
                if p.is_absolute():
                    return p
                return Path(rest).resolve()
    return None


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _pivot_is_true_or_blank(v: Any) -> bool:
    """TRUE or blank per user: include empty; include explicit true; exclude explicit false."""
    if v is None:
        return True
    if isinstance(v, bool):
        return v is True
    if isinstance(v, str) and not v.strip():
        return True
    if isinstance(v, (int, float)) and v == 1:
        return True
    s = str(v).strip().upper()
    if s in ("TRUE", "YES", "1"):
        return True
    if s in ("FALSE", "NO", "0"):
        return False
    return False


def _load_sheet_as_dicts(path: Path) -> list[dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header_raw = next(rows, None)
        if not header_raw:
            return []
        headers = [str(h) if h is not None else "" for h in header_raw]
        out: list[dict[str, Any]] = []
        for row in rows:
            if row is None:
                continue
            d: dict[str, Any] = {}
            for i, name in enumerate(headers):
                if not name:
                    continue
                d[name] = row[i] if i < len(row) else None
            out.append(d)
        return out
    finally:
        wb.close()


def _cell_cap(headers: list[str], i: int, reason_col: str | None, max_width: int) -> int:
    h = headers[i] if i < len(headers) else ""
    if reason_col and h == reason_col:
        return _REASON_PLAIN_MAX_CHARS
    if h == COL_COMPANY:
        return 80
    return max_width


def _fmt_table(
    headers: list[str], data_rows: list[list[Any]], max_width: int = 120, reason_col: str | None = None
) -> str:
    if not data_rows:
        return "(none)\n"
    widths = [len(h) for h in headers]
    for r in data_rows:
        for i, cell in enumerate(r):
            if i < len(widths):
                cap = _cell_cap(headers, i, reason_col, max_width)
                widths[i] = max(widths[i], min(len(str(cell)), cap))
    widths = [min(w, _cell_cap(headers, i, reason_col, max_width)) for i, w in enumerate(widths)]

    def trunc(s: str, w: int) -> str:
        s = s.replace("\n", " ")
        return s if len(s) <= w else s[: w - 1] + "…"

    sep = " | "
    line0 = sep.join(trunc(headers[i], widths[i]) for i in range(len(headers)))
    bar = sep.join("-" * widths[i] for i in range(len(headers)))
    lines = [line0, bar]
    for r in data_rows:
        cells = [trunc(str(r[i]) if i < len(r) else "", widths[i]) for i in range(len(headers))]
        lines.append(sep.join(cells))
    return "\n".join(lines) + "\n"


def _html_table(headers: list[str], data_rows: list[list[Any]], reason_col: str | None = None) -> str:
    if not data_rows:
        return '<p style="color:#5f6368;font-style:italic;">(none)</p>'
    ths = "".join(f"<th style='{_TH}'>{html.escape(str(h))}</th>" for h in headers)
    reason_idx = headers.index(reason_col) if reason_col and reason_col in headers else None
    body_rows: list[str] = []
    for ri, r in enumerate(data_rows):
        base = _TD if ri % 2 == 0 else _TD_ALT
        rbase = _TD_REASON if ri % 2 == 0 else _TD_REASON_ALT
        tds: list[str] = []
        for i in range(len(headers)):
            style = rbase if reason_idx is not None and i == reason_idx else base
            cell = str(r[i]) if i < len(r) else ""
            tds.append(f"<td style='{style}'>{html.escape(cell)}</td>")
        body_rows.append(f"<tr>{''.join(tds)}</tr>")
    return (
        f"<div style='{_TABLE_WRAP}'>"
        f"<table style='{_TABLE}' cellpadding='0' cellspacing='0' role='presentation'>"
        f"<thead><tr>{ths}</tr></thead><tbody>{''.join(body_rows)}</tbody></table></div>"
    )


GAP_UP_INCLUDE_ALL_PCT = 15.0
GAP_CLOSE_BUCKET_MIN = 10


def _row_symbol(r: dict[str, Any]) -> str:
    return str(r.get(COL_SYMBOL) or "").strip().upper()


def _gap_close_bucket(
    rows: list[dict[str, Any]],
    *,
    gap_up_min_pct: float = GAP_UP_INCLUDE_ALL_PCT,
    min_rows: int = GAP_CLOSE_BUCKET_MIN,
) -> tuple[str, list[str], list[list[Any]]]:
    """
    Gap-close leaders for digest / EP watchlist:
    - Include every ticker with gap_up_pct >= gap_up_min_pct (default 15%).
    - If fewer than min_rows (default 10), pad with highest gap_close_pct not already listed.
    """
    hdrs = [COL_SYMBOL, COL_YAHOO, COL_COMPANY, COL_GAP_UP, COL_GAP_CLOSE]

    big_gap_up = [
        r
        for r in rows
        if (g := _to_float(r.get(COL_GAP_UP))) is not None and g >= gap_up_min_pct
    ]
    big_gap_up.sort(
        key=lambda r: _to_float(r.get(COL_GAP_CLOSE)) or float("-inf"),
        reverse=True,
    )

    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in big_gap_up:
        sym = _row_symbol(r)
        if sym and sym not in seen:
            seen.add(sym)
            chosen.append(r)

    if len(chosen) < min_rows:
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            g = _to_float(r.get(COL_GAP_CLOSE))
            if g is None:
                continue
            scored.append((g, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        for _g, r in scored:
            if len(chosen) >= min_rows:
                break
            sym = _row_symbol(r)
            if sym and sym not in seen:
                seen.add(sym)
                chosen.append(r)

    data = [
        [
            r.get(COL_SYMBOL) or "",
            r.get(COL_YAHOO) or "",
            (r.get(COL_COMPANY) or ""),
            r.get(COL_GAP_UP, ""),
            r.get(COL_GAP_CLOSE, ""),
        ]
        for r in chosen
    ]
    title = (
        f"Gap close leaders (all gap_up >= {gap_up_min_pct:g}%; "
        f"else top {min_rows} by {COL_GAP_CLOSE})"
    )
    return title, hdrs, data


def _digest_sections(
    rows: list[dict[str, Any]],
) -> tuple[list[tuple[str, list[str], list[list[Any]]]], int]:
    def top_n_by_col(col: str, n: int = 10) -> tuple[str, list[str], list[list[Any]]]:
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            g = _to_float(r.get(col))
            if g is None:
                continue
            scored.append((g, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:n]
        hdrs = [COL_SYMBOL, COL_YAHOO, COL_COMPANY, COL_GAP_UP, COL_GAP_CLOSE]
        data: list[list[Any]] = []
        for _g, r in top:
            data.append(
                [
                    r.get(COL_SYMBOL) or "",
                    r.get(COL_YAHOO) or "",
                    (r.get(COL_COMPANY) or ""),
                    r.get(COL_GAP_UP, ""),
                    r.get(COL_GAP_CLOSE, ""),
                ]
            )
        title = f"Top 10 by {col} (highest first)"
        return title, hdrs, data

    t1 = top_n_by_col(COL_GAP_UP)
    t2 = _gap_close_bucket(rows)

    pivot_rows: list[dict[str, Any]] = []
    for r in rows:
        sym = r.get(COL_SYMBOL)
        if sym is None or (isinstance(sym, str) and not str(sym).strip()):
            continue
        if _pivot_is_true_or_blank(r.get(COL_PIVOT)):
            pivot_rows.append(r)
    pivot_rows.sort(key=lambda x: str(x.get(COL_SYMBOL, "")))
    h2 = [COL_SYMBOL, COL_YAHOO, COL_COMPANY, COL_PIVOT, COL_GAP_UP, COL_GAP_CLOSE]
    t2_rows: list[list[Any]] = []
    for r in pivot_rows:
        t2_rows.append(
            [
                r.get(COL_SYMBOL) or "",
                r.get(COL_YAHOO) or "",
                (r.get(COL_COMPANY) or ""),
                r.get(COL_PIVOT, ""),
                r.get(COL_GAP_UP, ""),
                r.get(COL_GAP_CLOSE, ""),
            ]
        )
    t3_title = f"All tickers where {COL_PIVOT} is TRUE or blank"
    sections = [t1, t2, (t3_title, h2, t2_rows)]
    return sections, len(pivot_rows)


def _digest_gemini_cfg() -> dict[str, Any]:
    from src.config_loader import get_config

    gem = get_config().get("gemini") or {}
    return dict(gem.get("episodal_digest") or {})


def _ai_reasons_enabled(cfg: dict[str, Any]) -> bool:
    v = os.getenv("EPISODAL_DIGEST_AI_REASONS", "").strip().lower()
    if v in ("0", "false", "no", "off", "skip"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return bool(cfg.get("enable_ai_reasons", True))


def _symbol_from_row(row: list[Any], hdrs: list[str]) -> str:
    if COL_SYMBOL not in hdrs:
        return ""
    i = hdrs.index(COL_SYMBOL)
    return str(row[i] if i < len(row) else "").strip().upper()


def _parse_reason_json_array(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    t = (text or "").strip()
    if not t:
        return out
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", t, re.I)
    if fence:
        t = fence.group(1).strip()
    m = re.search(r"\[[\s\S]*\]", t)
    if not m:
        return out
    try:
        arr = json.loads(m.group(0))
    except json.JSONDecodeError:
        logger.warning("episodal_digest: failed to parse Gemini JSON: %s", t[:400])
        return out
    if not isinstance(arr, list):
        return out
    for item in arr:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").strip().upper()
        reason = str(item.get("reason") or "").strip()
        if sym:
            out[sym] = reason
    return out


def _gemini_surge_reasons_batch(
    batch_items: list[dict[str, Any]],
    *,
    section_title: str,
    use_google_search: bool,
) -> dict[str, str]:
    from google.genai import types

    from src.gemini_client import generate_with_tools

    payload = json.dumps(batch_items, separators=(",", ":"), default=str)
    prompt = (
        "For each row, answer like: \"Why did this stock surge or gap today?\" using the **exact issuer** described by "
        "`symbol`, `company_name` (when present), and `yahoo_symbol` (Yahoo quote key, e.g. BRK-B). "
        "Do **not** substitute a different company that happens to share a similar ticker. "
        "If `company_name` is empty, still use `yahoo_symbol` + `symbol` to identify the listing.\n"
        "Anchor on **today** and the **latest regular-session** narrative. Do not treat this as a hypothetical future scenario.\n"
        f"Screener section: {section_title}\n\n"
        "Each JSON object includes symbol, optional company_name, yahoo_symbol, and gap metrics from our export (not live prices).\n"
        "When **Google Search** is enabled, corroborate catalysts using reputable public finance sources — in particular "
        "**Google Finance** (google.com/finance) and **Yahoo Finance** (finance.yahoo.com) for the same issuer "
        "(search using company_name and/or yahoo_symbol as appropriate). Prefer summaries consistent with those portals’ "
        "quotes/news when available.\n"
        "If search is disabled, use your best current knowledge for **today's** move for that same issuer.\n"
        "Plausible drivers: earnings, guidance, FDA/clinical, M&A, contracts, legal, leadership, sector rotation, "
        "analyst actions, short/meme chatter, name-specific macro, etc.\n"
        "Rules: 1–2 sentences per symbol, plain English. Do not invent specific headlines; if nothing credible is found, say so briefly "
        "(e.g. no clear public catalyst; may be technical or flow).\n"
        "Include every input symbol exactly once.\n\n"
        'Return ONLY a JSON array like [{"symbol":"ABC","reason":"..."},...]. No markdown code fences.\n\n'
        f"INPUT:\n{payload}"
    )
    tools = [types.Tool(google_search=types.GoogleSearch())] if use_google_search else None
    try:
        raw = generate_with_tools(
            prompt, tools=tools, temperature=0.35, max_output_tokens=8192
        )
        parsed = _parse_reason_json_array(raw)
        if parsed:
            return parsed
    except Exception as exc:  # noqa: BLE001
        logger.warning("episodal_digest: Gemini batch failed: %s", exc)
    if use_google_search:
        try:
            raw2 = generate_with_tools(
                prompt, tools=None, temperature=0.35, max_output_tokens=8192
            )
            return _parse_reason_json_array(raw2)
        except Exception as exc2:  # noqa: BLE001
            logger.warning("episodal_digest: Gemini retry without search failed: %s", exc2)
    return {}


def _groq_skip_reason_message() -> str:
    return (
        "(AI reasons skipped: active model is Groq — Gemini + Google Search required. "
        "Change model in Ticker Analysis UI.)"
    )


def _fill_reason_column(
    title: str,
    hdrs: list[str],
    data: list[list[Any]],
    *,
    cfg: dict[str, Any],
    cache: dict[str, str],
    max_rows_for_api: int | None,
) -> tuple[list[str], list[list[Any]]]:
    if not data:
        return hdrs + [COL_REASON], []
    batch_size = int(cfg.get("reason_batch_size") or 12)
    batch_size = max(4, min(batch_size, 24))
    use_search = bool(cfg.get("use_google_search", True))
    n_api = len(data) if max_rows_for_api is None else min(len(data), max_rows_for_api)

    for start in range(0, n_api, batch_size):
        chunk_rows = data[start : start + batch_size]
        items: list[dict[str, Any]] = []
        for row in chunk_rows:
            sk = _symbol_from_row(row, hdrs)
            if not sk or sk in cache:
                continue
            obj: dict[str, Any] = {"symbol": sk}
            for j, h in enumerate(hdrs):
                if h == COL_SYMBOL or not h:
                    continue
                if j < len(row):
                    obj[h] = row[j]
            items.append(obj)
        if items:
            got = _gemini_surge_reasons_batch(
                items,
                section_title=title,
                use_google_search=use_search,
            )
            cache.update(got)

    new_hdrs = hdrs + [COL_REASON]
    new_rows: list[list[Any]] = []
    for i, row in enumerate(data):
        sk = _symbol_from_row(row, hdrs)
        if max_rows_for_api is not None and i >= max_rows_for_api:
            reason = (
                "— (AI blurb only for first rows; see episodal_digest.max_pivot_reason_rows in config/gemini.yaml)"
            )
        elif not sk:
            reason = ""
        else:
            reason = cache.get(sk, "").strip() or "(no AI blurb returned)"
        new_rows.append(list(row) + [reason])
    return new_hdrs, new_rows


def _enrich_sections_with_ai_reasons(
    sections: list[tuple[str, list[str], list[list[Any]]]],
) -> list[tuple[str, list[str], list[list[Any]]]]:
    cfg = _digest_gemini_cfg()
    if not _ai_reasons_enabled(cfg):
        return sections

    from src.config_loader import get_gemini_api_key

    from genai_llm_kit.client import active_model_spec

    spec = active_model_spec()
    if spec.provider == "groq":
        logger.warning(
            "episodal_digest: Groq model %s selected — AI surge reasons skipped",
            spec.id,
        )
        msg = _groq_skip_reason_message()
        out_groq: list[tuple[str, list[str], list[list[Any]]]] = []
        for title, hdrs, data in sections:
            if not data:
                out_groq.append((title, hdrs, data))
                continue
            new_hdrs = hdrs + [COL_REASON]
            new_data = [list(r) + [msg] for r in data]
            out_groq.append((title, new_hdrs, new_data))
        return out_groq

    try:
        get_gemini_api_key()
    except ValueError:
        msg = "(Set GEMINI_API_KEY or GOOGLE_API_KEY in .env for AI surge reasons.)"
        out: list[tuple[str, list[str], list[list[Any]]]] = []
        for title, hdrs, data in sections:
            if not data:
                out.append((title, hdrs, data))
                continue
            new_hdrs = hdrs + [COL_REASON]
            new_data = [list(r) + [msg] for r in data]
            out.append((title, new_hdrs, new_data))
        return out

    cache: dict[str, str] = {}
    max_pivot = int(cfg.get("max_pivot_reason_rows") or 30)
    max_pivot = max(5, min(max_pivot, 80))
    out2: list[tuple[str, list[str], list[list[Any]]]] = []
    for idx, (title, hdrs, data) in enumerate(sections):
        if not data:
            out2.append((title, hdrs, data))
            continue
        max_api = max_pivot if idx == 2 else None
        nh, nd = _fill_reason_column(title, hdrs, data, cfg=cfg, cache=cache, max_rows_for_api=max_api)
        out2.append((title, nh, nd))
    return out2


def build_episodal_digest_body(xlsx_path: Path) -> str:
    rows = _load_sheet_as_dicts(xlsx_path)
    if not rows:
        return f"No data rows read from:\n{xlsx_path}\n"

    sections, pivot_count = _digest_sections(rows)
    sections = _enrich_sections_with_ai_reasons(sections)
    parts = [
        "Episodal pivot digest (scheduled run)",
        "",
        "“Why up today (AI)” is model output + optional web search — verify yourself; not investment advice.",
        "",
        f"Source file:\n{xlsx_path}",
        "",
    ]
    for title, hdrs, data in sections:
        rc = COL_REASON if COL_REASON in hdrs else None
        parts.extend([title, _fmt_table(hdrs, data, reason_col=rc), ""])
    parts.append(f"Count: {pivot_count}")
    return "\n".join(parts).rstrip() + "\n"


def build_episodal_digest_html(xlsx_path: Path) -> str:
    rows = _load_sheet_as_dicts(xlsx_path)
    if not rows:
        return (
            "<html><body style='font-family:system-ui,sans-serif;padding:16px;'>"
            f"<p>No data rows read from: <code>{html.escape(str(xlsx_path))}</code></p></body></html>"
        )

    sections, pivot_count = _digest_sections(rows)
    sections = _enrich_sections_with_ai_reasons(sections)
    blocks: list[str] = [
        "<html><body style='margin:0;padding:20px;background:#f5f5f5;'>",
        f"<div style='max-width:{_REASON_HTML_MAX_WIDTH_PX}px;margin:0 auto;background:#fff;padding:24px 28px;border-radius:12px;"
        "box-shadow:0 1px 4px rgba(0,0,0,.08);'>",
        "<h1 style='color:#202124;font-size:22px;margin:0 0 8px 0;'>Episodal pivot digest</h1>",
        "<p style='color:#5f6368;margin:0 0 12px 0;font-size:14px;'>Scheduled run · tables below</p>",
        "<p style='color:#5f6368;font-size:12px;margin:0 0 20px 0;line-height:1.45;'>"
        "<strong>Why up today (AI):</strong> Generated with Gemini; may be incomplete or wrong. "
        "Not investment advice.</p>",
        f"<p style='color:#5f6368;font-size:13px;margin:0 0 24px 0;'><strong>Source:</strong> "
        f"<code style='background:#e8f0fe;padding:2px 6px;border-radius:4px;'>"
        f"{html.escape(str(xlsx_path))}</code></p>",
    ]
    for title, hdrs, data in sections:
        blocks.append(f"<h2 style='{_H2}'>{html.escape(title)}</h2>")
        rc = COL_REASON if COL_REASON in hdrs else None
        blocks.append(_html_table(hdrs, data, reason_col=rc))
    blocks.append(
        f"<p style='margin-top:20px;color:#5f6368;font-size:14px;'><strong>Total rows:</strong> "
        f"{pivot_count}</p></div></body></html>"
    )
    return "".join(blocks)


def episodal_digest_subject() -> str:
    return "Episodal pivot digest — gaps, pivot picks & AI surge notes"
