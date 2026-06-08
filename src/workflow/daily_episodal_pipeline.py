"""
Daily episodal pipeline: Robinhood screener → pivot report → email → warehouse + EP watchlist.

Callable from CLI (run_daily_episodal_jobs.py) or Streamlit on-demand UI.
"""

from __future__ import annotations

import html
import os
import smtplib
import subprocess
import sys
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path
from ssl import create_default_context
from typing import Iterator
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from src.analysis.ep_watchlist import append_pm_watchlist_from_pivot, watchlist_enabled
from src.analysis.episodal_digest import (
    build_episodal_digest_body,
    build_episodal_digest_html,
    episodal_digest_subject,
    parse_episodal_xlsx_path_from_report_stdout,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TO = "manohar.kar@gmail.com"
PM_MARKER = PROJECT_ROOT / "output" / ".daily_episodal_last_ok_pm"


@dataclass
class DailyEpisodalResult:
    success: bool
    exit_code: int
    summary: str = ""
    screener_stdout: str = ""
    screener_stderr: str = ""
    report_stdout: str = ""
    report_stderr: str = ""
    pivot_xlsx: Path | None = None
    watchlist_rows: int = 0
    warehouse_snapshots: int = 0
    warehouse_bars: int = 0
    report_ymd: str = ""
    screener_ran: bool = False
    log_lines: list[str] = field(default_factory=list)


def default_report_ymd() -> str:
    """Today in DAILY_JOBS_TZ as YYYYMMDD."""
    tz_name = os.environ.get("DAILY_JOBS_TZ", "America/New_York")
    return datetime.now(ZoneInfo(tz_name)).date().strftime("%Y%m%d")


def normalize_report_ymd(report_date: str | date | None) -> str:
    if report_date is None:
        return default_report_ymd()
    if isinstance(report_date, date):
        return report_date.strftime("%Y%m%d")
    s = str(report_date).strip()
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"Invalid report date {report_date!r}; expected YYYYMMDD.")
    return s


def report_ymd_to_date(ymd: str) -> date:
    return datetime.strptime(ymd, "%Y%m%d").date()


def _daily_ok_marker_path() -> Path:
    env = os.environ.get("EPISODAL_OK_MARKER_PATH", "").strip()
    if env:
        return Path(env)
    return PROJECT_ROOT / "output" / ".daily_episodal_last_ok"


def _write_daily_ok_marker() -> None:
    skip = os.environ.get("EPISODAL_SKIP_OK_MARKER", "").strip().lower()
    if skip in ("1", "true", "yes", "on"):
        return
    p = _daily_ok_marker_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(date.today().strftime("%Y%m%d"), encoding="utf-8")


def load_pipeline_env() -> None:
    load_dotenv(PROJECT_ROOT / ".env")


def smtp_configured() -> bool:
    load_pipeline_env()
    return all(
        os.environ.get(k)
        for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM")
    )


def send_email(*, subject: str, plain_body: str, html_body: str | None = None) -> None:
    if not smtp_configured():
        raise RuntimeError(
            "SMTP is not fully configured. Set SMTP_HOST, SMTP_PORT, SMTP_USER, "
            "SMTP_PASSWORD, and SMTP_FROM in .env (see .env.example)."
        )
    to_addr = os.environ.get("DAILY_REPORT_EMAIL_TO", DEFAULT_TO).strip() or DEFAULT_TO
    host = os.environ["SMTP_HOST"].strip()
    port = int(os.environ["SMTP_PORT"].strip())
    user = os.environ["SMTP_USER"].strip()
    password = os.environ["SMTP_PASSWORD"]
    from_addr = os.environ["SMTP_FROM"].strip()

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(plain_body, subtype="plain", charset="utf-8")
    if html_body:
        msg.add_alternative(html_body, subtype="html", charset="utf-8")

    context = create_default_context()
    with smtplib.SMTP(host, port, timeout=60) as server:
        server.starttls(context=context)
        server.login(user, password)
        server.send_message(msg)


_PRE_BOX = (
    "background:#f8f9fa;border:1px solid #dadce0;border-radius:8px;padding:14px 16px;"
    "overflow-x:auto;font-size:13px;line-height:1.45;color:#202124;white-space:pre-wrap;"
)


def _failure_email_html(title: str, plain_detail: str) -> str:
    esc = html.escape(plain_detail.strip() or "(no output)")
    return (
        "<html><body style='margin:0;padding:20px;background:#f5f5f5;font-family:system-ui,sans-serif;'>"
        "<div style='max-width:720px;margin:0 auto;background:#fff;padding:24px;border-radius:12px;"
        "box-shadow:0 1px 4px rgba(0,0,0,.08);'>"
        f"<h1 style='color:#c5221f;font-size:18px;margin:0 0 14px 0;'>{html.escape(title)}</h1>"
        f"<pre style='{_PRE_BOX}'>{esc}</pre></div></body></html>"
    )


def _success_email_html(s1: str, out: str) -> str:
    parts: list[str] = [
        "<html><body style='margin:0;padding:20px;background:#f5f5f5;font-family:system-ui,sans-serif;'>",
        "<div style='max-width:720px;margin:0 auto;background:#fff;padding:24px 28px;border-radius:12px;"
        "box-shadow:0 1px 4px rgba(0,0,0,.08);'>",
        "<h1 style='color:#1967D2;font-size:22px;margin:0 0 8px 0;'>Daily stock reports are ready</h1>",
        "<p style='color:#5f6368;margin:0 0 8px 0;font-size:14px;'>"
        "Screener and episodal pivot finished for this run.</p>",
    ]
    if (s1 or "").strip():
        parts.append(
            "<h2 style='color:#1967D2;font-size:16px;margin:22px 0 10px 0;padding-bottom:6px;"
            "border-bottom:2px solid #4285F4;'>Robinhood screener</h2>"
        )
        parts.append(f"<pre style='{_PRE_BOX}'>{html.escape(s1.strip())}</pre>")
    parts.append(
        "<h2 style='color:#1967D2;font-size:16px;margin:22px 0 10px 0;padding-bottom:6px;"
        "border-bottom:2px solid #4285F4;'>Episodal pivot</h2>"
    )
    parts.append(f"<pre style='{_PRE_BOX}'>{html.escape(out or '')}</pre>")
    parts.append("</div></body></html>")
    return "".join(parts)


def _digest_missing_html(xlsx_repr: str, r2_stdout: str) -> str:
    return (
        "<html><body style='margin:0;padding:20px;background:#f5f5f5;font-family:system-ui,sans-serif;'>"
        "<div style='max-width:720px;margin:0 auto;background:#fff;padding:24px;border-radius:12px;'>"
        "<h1 style='color:#b06000;font-size:18px;'>Episodal digest: file not found</h1>"
        f"<p style='color:#5f6368;'>Parsed path: <code>{html.escape(xlsx_repr)}</code></p>"
        f"<h2 style='color:#1967D2;margin-top:20px;'>Episodal stdout</h2>"
        f"<pre style='{_PRE_BOX}'>{html.escape(r2_stdout or '(empty)')}</pre></div></body></html>"
    )


def _run_step(args: list[str]) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, *args]
    return subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        timeout=7200,
    )


@contextmanager
def _pipeline_env(*, skip_ok_marker: bool, pm_watchlist: bool) -> Iterator[None]:
    keys = ("EPISODAL_SKIP_OK_MARKER", "EPISODAL_OK_MARKER_PATH")
    saved = {k: os.environ.get(k) for k in keys}
    try:
        if skip_ok_marker:
            os.environ["EPISODAL_SKIP_OK_MARKER"] = "1"
        else:
            os.environ.pop("EPISODAL_SKIP_OK_MARKER", None)
        if pm_watchlist:
            os.environ["EPISODAL_OK_MARKER_PATH"] = str(PM_MARKER)
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_daily_episodal_pipeline(
    *,
    skip_ok_marker: bool = False,
    pm_watchlist: bool = False,
    report_date: str | date | None = None,
    run_screener: bool | None = None,
) -> DailyEpisodalResult:
    """
    Run the full daily episodal pipeline.

    report_date: YYYYMMDD (or date) for screener basename and pivot report; default today
    in DAILY_JOBS_TZ. run_screener: when None, runs screener only if report_date is today.

    On-demand (UI): skip_ok_marker=True, pm_watchlist=True so launchd markers are
    untouched and EP watchlist append uses PM rules.
    Scheduled (launchd): leave both False; the launch script sets EPISODAL_OK_MARKER_PATH.
    """
    load_pipeline_env()
    log: list[str] = []
    ymd = normalize_report_ymd(report_date)
    rd = report_ymd_to_date(ymd)
    do_screener = run_screener if run_screener is not None else (ymd == default_report_ymd())

    result = DailyEpisodalResult(
        success=False, exit_code=1, log_lines=log, report_ymd=ymd, screener_ran=do_screener
    )

    report_args = [
        str(PROJECT_ROOT / "run_episodal_pivot_report.py"),
        "--date",
        ymd,
        "--no-prompt",
    ]

    with _pipeline_env(skip_ok_marker=skip_ok_marker, pm_watchlist=pm_watchlist):
        try:
            log.append(f"Report date: {ymd} ({'screener + pivot' if do_screener else 'pivot only'})")
            if do_screener:
                screener_args = [
                    str(PROJECT_ROOT / "run_robinhood_screener.py"),
                    "--scheduled",
                    "--date",
                    ymd,
                ]
                log.append("Starting Robinhood screener…")
                r1 = _run_step(screener_args)
            else:
                log.append(
                    f"Skipping screener; expecting data/robinhood_screener_{ymd}* already on disk."
                )
                r1 = subprocess.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout=f"(skipped) Using existing screener export for {ymd}",
                    stderr="",
                )
            result.screener_stdout = r1.stdout or ""
            result.screener_stderr = r1.stderr or ""
            if r1.returncode != 0:
                detail = result.screener_stdout + "\n" + result.screener_stderr
                plain = (
                    f"Step: Robinhood screener\nExit code: {r1.returncode}\n\n"
                    f"{detail.strip() or '(no output)'}"
                )
                try:
                    send_email(
                        subject="[Stocks] Daily episodal jobs FAILED (screener)",
                        plain_body=plain,
                        html_body=_failure_email_html(
                            "Daily episodal jobs FAILED (screener)", plain
                        ),
                    )
                except Exception as mail_exc:
                    log.append(f"Email failed: {mail_exc}")
                result.summary = "Robinhood screener failed."
                result.exit_code = 1
                return result

            log.append("Screener OK. Starting episodal pivot report…")
            r2 = _run_step(report_args)
            result.report_stdout = r2.stdout or ""
            result.report_stderr = r2.stderr or ""
            if r2.returncode != 0:
                detail = result.report_stdout + "\n" + result.report_stderr
                plain = (
                    f"Screener step completed.\nStep: Episodal pivot report\n"
                    f"Exit code: {r2.returncode}\n\n{detail.strip() or '(no output)'}"
                )
                try:
                    send_email(
                        subject="[Stocks] Daily episodal jobs FAILED (pivot report)",
                        plain_body=plain,
                        html_body=_failure_email_html(
                            "Daily episodal jobs FAILED (pivot report)", plain
                        ),
                    )
                except Exception as mail_exc:
                    log.append(f"Email failed: {mail_exc}")
                result.summary = "Episodal pivot report failed."
                result.exit_code = 1
                return result

            out = result.report_stdout.strip()
            s1 = result.screener_stdout.strip()
            parts = ["Daily stock reports are ready to review.", ""]
            if s1:
                parts.extend(["--- Robinhood screener ---", s1, ""])
            parts.extend(["--- Episodal pivot ---", out or "(no stdout)"])
            plain = "\n".join(parts)
            try:
                send_email(
                    subject="Daily stock reports are ready to review",
                    plain_body=plain,
                    html_body=_success_email_html(s1, out or ""),
                )
                log.append("Sent summary email.")
            except Exception as mail_exc:
                log.append(f"Summary email failed: {mail_exc}")
                result.summary = f"Pivot OK but summary email failed: {mail_exc}"
                result.exit_code = 1
                return result

            xlsx = parse_episodal_xlsx_path_from_report_stdout(result.report_stdout)
            result.pivot_xlsx = xlsx
            try:
                if xlsx is None or not xlsx.is_file():
                    plain = (
                        "The batch finished but the digest could not find the Excel path.\n"
                        f"Parsed path: {xlsx!r}\n\nEpisodal stdout:\n{result.report_stdout or '(empty)'}"
                    )
                    send_email(
                        subject="[Stocks] Episodal pivot digest (file not found)",
                        plain_body=plain,
                        html_body=_digest_missing_html(repr(xlsx), result.report_stdout or ""),
                    )
                    log.append("Digest email sent (workbook path not found).")
                else:
                    send_email(
                        subject=episodal_digest_subject(),
                        plain_body=build_episodal_digest_body(xlsx),
                        html_body=build_episodal_digest_html(xlsx),
                    )
                    log.append("Sent digest email.")
                    try:
                        from src.storage.db import warehouse_enabled
                        from src.storage.ingest import ingest_pivot_workbook

                        if warehouse_enabled():
                            counts = ingest_pivot_workbook(xlsx)
                            result.warehouse_snapshots = int(counts.get("snapshots", 0))
                            result.warehouse_bars = int(counts.get("bars", 0))
                            log.append(
                                f"Warehouse: {result.warehouse_snapshots} snapshot(s), "
                                f"{result.warehouse_bars} bar(s)."
                            )
                    except Exception as wh_exc:
                        log.append(f"Warehouse ingest failed: {wh_exc}")
                    if watchlist_enabled():
                        try:
                            n = append_pm_watchlist_from_pivot(xlsx, report_date=rd)
                            result.watchlist_rows = n
                            log.append(f"EP watchlist: appended {n} row(s).")
                        except Exception as wl_exc:
                            log.append(f"EP watchlist append failed: {wl_exc}")
                            try:
                                wl_plain = f"{wl_exc}\n\n{traceback.format_exc()}"
                                send_email(
                                    subject="[Stocks] EP watchlist append FAILED (PM batch)",
                                    plain_body=wl_plain,
                                    html_body=_failure_email_html(
                                        "EP watchlist append FAILED (PM batch)", wl_plain
                                    ),
                                )
                            except Exception as mail3:
                                log.append(f"Watchlist failure email failed: {mail3}")
                    elif pm_watchlist:
                        log.append(
                            "EP watchlist skipped (EP_WATCHLIST_ENABLED=0 or not PM slot)."
                        )
            except Exception as digest_exc:
                log.append(f"Digest step failed: {digest_exc}")
                try:
                    plain = f"{digest_exc}\n\n{traceback.format_exc()}"
                    send_email(
                        subject="[Stocks] Episodal pivot digest FAILED",
                        plain_body=plain,
                        html_body=_failure_email_html("Episodal pivot digest FAILED", plain),
                    )
                except Exception as mail2:
                    log.append(f"Digest failure email failed: {mail2}")

            _write_daily_ok_marker()
            result.success = True
            result.exit_code = 0
            bits = [f"Pipeline completed successfully for {ymd}."]
            if xlsx and xlsx.is_file():
                bits.append(f"Pivot: `{xlsx}`")
            if result.watchlist_rows:
                bits.append(f"EP watchlist: {result.watchlist_rows} row(s) appended.")
            result.summary = " ".join(bits)
            log.append(result.summary)
            return result

        except subprocess.TimeoutExpired as e:
            tb = traceback.format_exc()
            plain = f"{e}\n\n{tb}"
            try:
                send_email(
                    subject="[Stocks] Daily episodal jobs FAILED (timeout)",
                    plain_body=plain,
                    html_body=_failure_email_html("Daily episodal jobs FAILED (timeout)", plain),
                )
            except Exception as mail_exc:
                log.append(f"Email failed: {mail_exc}")
            result.summary = "Pipeline timed out."
            result.exit_code = 1
            log.append(tb)
            return result
        except Exception:
            tb = traceback.format_exc()
            try:
                send_email(
                    subject="[Stocks] Daily episodal jobs FAILED (unexpected)",
                    plain_body=tb,
                    html_body=_failure_email_html("Daily episodal jobs FAILED (unexpected)", tb),
                )
            except Exception as mail_exc:
                log.append(f"Email failed: {mail_exc}")
            result.summary = "Pipeline failed with an unexpected error."
            result.exit_code = 1
            log.append(tb)
            return result
