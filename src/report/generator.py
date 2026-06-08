"""
Report generator for shortlisted tickers with scores and spike probabilities.
Outputs Markdown and optional HTML to output_dir.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Template


REPORT_MD_TEMPLATE = """# Stock Price Spike Predictor Report

**Generated:** {{ generated_at }}

## Summary

- **Shortlisted tickers:** {{ count }}
- **Earnings date range:** {{ date_range }}
- **Score threshold:** {{ score_threshold }}

## Shortlisted Tickers

| Ticker | Company | Earnings Date | Score | Spike Probability | Summary |
|--------|---------|---------------|-------|-------------------|---------|
{% for row in rows %}
| {{ row.ticker }} | {{ row.company }} | {{ row.date }} | {{ row.score }} | {{ "%.1f"|format(row.spike_probability * 100) }}% | {{ row.summary or "-" }} |
{% endfor %}

---

*Report from Stock Price Spike Predictor workflow.*
"""

REPORT_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Spike Predictor Report - {{ generated_at }}</title>
  <style>
    :root {
      --google-blue: #4285F4;
      --google-blue-dark: #1967D2;
      --google-blue-tint: #E8F0FE;
    }
    body { font-family: system-ui, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem; background: #fafafa; }
    h1 { color: #1a1a2e; }
    .meta { color: #666; margin-bottom: 1.5rem; }
    .panel {
      background: var(--google-blue-tint);
      border: 1px solid var(--google-blue);
      border-radius: 8px;
      padding: 1rem 1.25rem 1.25rem;
      margin-bottom: 1.25rem;
      box-shadow: 0 1px 2px rgba(66, 133, 244, 0.12);
    }
    .panel h2 {
      color: var(--google-blue-dark);
      font-size: 1.1rem;
      margin: 0 0 0.75rem;
      padding-bottom: 0.5rem;
      border-bottom: 2px solid var(--google-blue);
    }
    table { width: 100%; border-collapse: collapse; background: #fff; border-radius: 6px; overflow: hidden; }
    th, td { border: 1px solid #c6dafc; padding: 0.5rem 0.75rem; text-align: left; }
    th { background: var(--google-blue); color: #fff; font-weight: 600; }
    tr:nth-child(even) { background: #f8fbff; }
    .prob { font-weight: 600; }
  </style>
</head>
<body>
  <h1>Stock Price Spike Predictor Report</h1>
  <p class="meta">Generated: {{ generated_at }}</p>
  <div class="panel">
    <h2>Summary</h2>
    <ul>
      <li><strong>Shortlisted tickers:</strong> {{ count }}</li>
      <li><strong>Earnings date range:</strong> {{ date_range }}</li>
      <li><strong>Score threshold:</strong> {{ score_threshold }}</li>
    </ul>
  </div>
  <div class="panel">
    <h2>Shortlisted tickers</h2>
    <table>
    <thead>
      <tr>
        <th>Ticker</th>
        <th>Company</th>
        <th>Earnings Date</th>
        <th>Score</th>
        <th>Spike Probability</th>
        <th>Summary</th>
      </tr>
    </thead>
    <tbody>
    {% for row in rows %}
      <tr>
        <td>{{ row.ticker }}</td>
        <td>{{ row.company }}</td>
        <td>{{ row.date }}</td>
        <td>{{ row.score }}</td>
        <td class="prob">{{ "%.1f"|format(row.spike_probability * 100) }}%</td>
        <td>{{ row.summary or "-" }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  </div>
  <p class="meta"><em>Report from Stock Price Spike Predictor workflow.</em></p>
</body>
</html>
"""


def generate_report(data: dict, output_dir: str | Path) -> Path:
    """
    Create report from shortlisted tickers + scores + spike probabilities.
    data: dict with keys "rows" (list of dicts with ticker, company, date, score, spike_probability, summary),
          "score_threshold", optional "date_range".
    Writes spike_predictor_report_YYYYMMDD_HHMMSS.md and .html to output_dir.
    Returns path to the Markdown report file.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    rows = data.get("rows", [])
    score_threshold = data.get("score_threshold", 7)
    date_range = data.get("date_range", "N/A")
    if rows:
        dates = [r.get("date") for r in rows if r.get("date") and r.get("date") != "TBD"]
        if dates:
            date_range = f"{min(dates)} to {max(dates)}"

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = f"spike_predictor_report_{ts}"

    ctx = {
        "generated_at": generated_at,
        "count": len(rows),
        "date_range": date_range,
        "score_threshold": score_threshold,
        "rows": rows,
    }

    md_path = output_dir / f"{base_name}.md"
    html_path = output_dir / f"{base_name}.html"

    md_content = Template(REPORT_MD_TEMPLATE).render(**ctx)
    md_path.write_text(md_content, encoding="utf-8")

    html_content = Template(REPORT_HTML_TEMPLATE).render(**ctx)
    html_path.write_text(html_content, encoding="utf-8")

    return md_path
