"""
Robinhood screener export: headed Playwright, persistent profile, manual login.

Intercepts JSON from Robinhood API responses where possible; falls back to DOM
links under /stocks/{SYMBOL}. For personal use only; respect Robinhood ToS.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from src.config_loader import PROJECT_ROOT

DEFAULT_SCREENER_URL = "https://robinhood.com/screener/d17d2a25-060e-4faf-8856-fc2914ea0426"
DEFAULT_PROFILE_DIR = PROJECT_ROOT / "data" / ".robinhood_browser_profile"
DATA_DIR = PROJECT_ROOT / "data"

# Skip obvious static assets when sniffing JSON endpoints
_SKIP_EXT = (".js", ".css", ".map", ".woff", ".woff2", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg")


def _stringify(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (str, int, float, bool)):
        return str(v)
    try:
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    except TypeError:
        return str(v)


def _symbol_from_obj(obj: dict[str, Any]) -> str | None:
    sym = obj.get("symbol")
    if isinstance(sym, str) and sym.strip():
        return sym.strip().upper()
    inst = obj.get("instrument")
    if isinstance(inst, dict):
        s = inst.get("symbol")
        if isinstance(s, str) and s.strip():
            return s.strip().upper()
    return None


def _flatten_stock_object(obj: dict[str, Any]) -> dict[str, str]:
    """Turn a nested API object into a flat dict suitable for CSV."""
    row: dict[str, str] = {}
    sym = _symbol_from_obj(obj)
    if sym:
        row["symbol"] = sym
    for k, v in obj.items():
        if k == "instrument" and isinstance(v, dict):
            for ik, iv in v.items():
                if ik in ("id", "rhs_id"):
                    continue
                row[f"instrument_{ik}"] = _stringify(iv)
        elif k not in ("instrument",):
            row[str(k)] = _stringify(v)
    if "symbol" not in row and sym:
        row["symbol"] = sym
    return row


def _collect_dicts_with_symbol(data: Any, found: list[dict[str, Any]], depth: int = 0) -> None:
    """Depth-first: collect every dict that has a stock symbol (direct or under instrument)."""
    if depth > 28:
        return
    if isinstance(data, dict):
        if _symbol_from_obj(data):
            found.append(data)
        for v in data.values():
            _collect_dicts_with_symbol(v, found, depth + 1)
    elif isinstance(data, list):
        for item in data:
            _collect_dicts_with_symbol(item, found, depth + 1)


def _parse_json_for_rows(text: str) -> list[dict[str, str]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    raw: list[dict[str, Any]] = []
    _collect_dicts_with_symbol(data, raw)
    out: list[dict[str, str]] = []
    for obj in raw:
        flat = _flatten_stock_object(obj)
        sym = flat.get("symbol", "").strip().upper()
        if sym:
            out.append(flat)
    return out


def _merge_by_symbol(rows: dict[str, dict[str, str]], new_rows: list[dict[str, str]]) -> None:
    for r in new_rows:
        sym = r.get("symbol", "").strip().upper()
        if not sym:
            continue
        if sym not in rows:
            rows[sym] = dict(r)
        else:
            rows[sym] = {**rows[sym], **r}


def _should_inspect_url(url: str) -> bool:
    u = url.lower().split("?")[0]
    if "robinhood.com" not in u:
        return False
    return not any(u.endswith(ext) for ext in _SKIP_EXT)


def _fieldnames_from_rows(rows: list[dict[str, str]]) -> list[str]:
    keys: set[str] = set()
    for r in rows:
        keys.update(r.keys())
    ordered = sorted(keys)
    if "symbol" in ordered:
        ordered.remove("symbol")
        return ["symbol"] + ordered
    return ordered


def write_robinhood_csv(rows: list[dict[str, str]], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fn = _fieldnames_from_rows(rows)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fn, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fn})
    return path


def write_robinhood_xlsx(rows: list[dict[str, str]], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fn = _fieldnames_from_rows(rows)
    wb = Workbook()
    ws = wb.active
    ws.title = "Screener"
    ws.append(fn)
    for r in rows:
        ws.append([r.get(k, "") for k in fn])
    wb.save(path)
    return path


def _scroll_to_load_more(page: Any, rounds: int = 35) -> None:
    """Scroll window and main scroll containers to trigger lazy-loaded results."""
    prev_h = 0
    for _ in range(rounds):
        page.evaluate(
            """() => {
  window.scrollTo(0, document.body.scrollHeight);
  const m = document.querySelector('main');
  if (m) { m.scrollTop = m.scrollHeight; }
  document.querySelectorAll('[class*="scroll"], [data-testid]').forEach(el => {
    try { el.scrollTop = el.scrollHeight; } catch (e) {}
  });
}"""
        )
        page.wait_for_timeout(600)
        h = page.evaluate(
            "() => Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)"
        )
        if h == prev_h:
            break
        prev_h = h


def _dom_stock_links(page: Any) -> list[dict[str, str]]:
    raw = page.evaluate(
        """() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('a[href*="/stocks/"]').forEach(a => {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\\/stocks\\/([A-Z0-9.-]+)/i);
    if (!m) return;
    const sym = m[1].toUpperCase();
    if (seen.has(sym)) return;
    seen.add(sym);
    const text = (a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 300);
    out.push({ symbol: sym, dom_link_text: text });
  });
  return out;
}"""
    )
    if not isinstance(raw, list):
        return []
    return [x for x in raw if isinstance(x, dict) and x.get("symbol")]


def run_robinhood_screener(
    screener_url: str = DEFAULT_SCREENER_URL,
    profile_dir: Path | None = None,
    output_basename: str | None = None,
    wait_stdin: bool = True,
    debug_pause: bool = False,
    scheduled_wait_seconds: float | None = None,
    fail_if_empty: bool = False,
) -> tuple[Path, Path]:
    """
    Launch headed Chromium with a persistent profile, open the screener, wait for login,
    then capture rows via API interception + DOM fallback and write CSV + XLSX under data/.

    Returns (csv_path, xlsx_path).
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise ImportError(
            "Playwright is required. Install with: pip install playwright && playwright install chromium"
        ) from e

    profile_dir = Path(profile_dir or DEFAULT_PROFILE_DIR)
    profile_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = (output_basename or f"robinhood_screener_{stamp}").strip()
    if base.endswith((".csv", ".xlsx")):
        base = Path(base).stem

    rows_by_symbol: dict[str, dict[str, str]] = {}

    def on_response(response: Any) -> None:
        try:
            if not _should_inspect_url(response.url):
                return
            try:
                body = response.body()
            except Exception:
                return
            if not body or len(body) > 50_000_000:
                return
            text = body.decode("utf-8", errors="replace")
            if not text.strip().startswith(("{", "[")):
                return
            parsed = _parse_json_for_rows(text)
            if parsed:
                _merge_by_symbol(rows_by_symbol, parsed)
        except Exception:
            return

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            viewport={"width": 1440, "height": 900},
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.on("response", on_response)

        print(
            "\nOpening Robinhood in a visible browser window.\n"
            "Log in if prompted, wait until your screener results are visible,\n"
            "then return here and press Enter to capture and save data.\n",
            flush=True,
        )
        page.goto(screener_url, wait_until="domcontentloaded", timeout=180000)

        if debug_pause:
            page.pause()

        if scheduled_wait_seconds is not None:
            ms = max(0, int(scheduled_wait_seconds * 1000))
            print(
                f"Scheduled wait: pausing {scheduled_wait_seconds:g}s before capture "
                "(ensure screener is visible in the browser)...",
                flush=True,
            )
            page.wait_for_timeout(ms)
        elif wait_stdin:
            input("Press Enter when logged in and screener results are loaded... ")
        else:
            print("Skipping stdin wait (--no-wait-stdin); capturing after load...", flush=True)
            page.wait_for_timeout(5000)

        _scroll_to_load_more(page)
        page.wait_for_timeout(1500)

        # Final DOM pass (helps when API shapes change)
        dom_rows = _dom_stock_links(page)
        _merge_by_symbol(rows_by_symbol, dom_rows)

        context.close()

    rows = sorted(rows_by_symbol.values(), key=lambda r: r.get("symbol", ""))
    if not rows:
        msg = (
            "No rows captured. The page structure or APIs may have changed.\n"
            "Try scrolling the results grid manually in the browser before confirming,\n"
            "or run with --debug to inspect the page."
        )
        if fail_if_empty:
            raise RuntimeError(msg)
        print(f"Warning: {msg}", file=sys.stderr)

    csv_path = DATA_DIR / f"{base}.csv"
    xlsx_path = DATA_DIR / f"{base}.xlsx"
    write_robinhood_csv(rows, csv_path)
    write_robinhood_xlsx(rows, xlsx_path)
    print(f"Wrote {csv_path}\nWrote {xlsx_path}\nRows: {len(rows)}")
    return csv_path, xlsx_path
