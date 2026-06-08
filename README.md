# Stock Price Spike Predictor

Workflow that reads tickers from Excel (produced by the scraper), evaluates **each ticker one at a time** via the **Stock Rules Analyzer** GEM using `config/prompts/scoring_rubric.txt`, and writes an Excel file sorted by total score. AI steps use the Google Gemini API.

## Workflow

### Offline step (outside workflow)

1. **Scraper** – Run `python run_scraper.py` to fetch the [Kiplinger weekly earnings calendar](https://www.kiplinger.com/investing/stocks/17494/next-week-earnings-calendar-stocks) and write data files named like `<source>_<date>.csv` / `<source>_<date>.xlsx` or `<source>_<week_start>.csv` / `<source>_<week_start>.xlsx` into `data/` (e.g. `kiplinger_2026-03-04.csv`).

### Robinhood screener (optional, logged-in)

Exports a saved [Robinhood screener](https://robinhood.com) to `data/` using a **visible** Chromium window (not headless). Session cookies can persist under `data/.robinhood_browser_profile/`.

1. Install Playwright and the Chromium browser binary (once per machine):

```bash
pip install -r requirements.txt
playwright install chromium
```

2. Run and log in when the window opens; when results are visible, press Enter in the terminal:

```bash
python run_robinhood_screener.py
```

Options: `--url`, `--profile-dir`, `-o` / `--output`, `--debug` (Playwright inspector), `--scheduled` (wait `SCHEDULED_SCREENER_WAIT_SECONDS` from `.env`, default **120**, then capture; exit with error if no rows). Use only in line with Robinhood’s terms for your own account.

### Episodal pivot report (Yahoo Finance)

After you have `data/robinhood_screener_YYYYMMDD*.csv` / `.xlsx` (if several exist for the same date, the report uses the **newest file by modification time**), build a spreadsheet with volume vs 20d MA, P/E, gap %, prior trend, and a **Potential Episodal Pivot** column. That flag is **true** only when gap-up, volume surge vs 20d MA, and prior-month sideways/down conditions all pass (catalyst is **not** used).

**Daily bars (NYSE):** Gap, volume, and trend use **one bar per trading day** in **America/New_York**. The anchor session is the **`--date` / prompt `YYYYMMDD`** (same as the screener file date). If that calendar day has no bar, the anchor is the **latest trading day on or before** that date (weekends/holidays). Gap is **Open(anchor) vs Close(prior trading day)**. When embedded `historicals` spans enough calendar days, it is aggregated to daily bars first; otherwise **Yahoo `1d` history** is used. P/E still prefers screener columns, then `yfinance` `info`. Columns `report_date_requested`, `anchor_trade_date`, and `anchor_date_resolution` document the anchor. `data_sources` lists price vs info sources.

```bash
python run_episodal_pivot_report.py
```

You will be prompted for `YYYYMMDD` (default: today). Use `--date YYYYMMDD`, `--file path/to.csv`, `--no-prompt`, or `--max-tickers N` for tests. Output: `output/episodal_pivot_YYYYMMDD_<timestamp>.xlsx`.

#### Scheduled weekday jobs (Mon–Fri, **6:00 AM**, **6:30 AM**, **6:45 AM**, **7:00 AM**, **7:30 AM**, **8:30 AM**, **10:30 AM**, and **1:30 PM** local Mac time)

`launchd` runs **`scripts/run_daily_episodal_launch.sh <pre600|pre630|pre645|pre700|am|early|mid|pm>`** at **6:00**, **6:30**, **6:45**, **7:00**, **7:30**, **8:30**, **10:30**, and **13:30** each weekday (one agent per slot: `scripts/com.stocks.dailyepisodal.{pre600,pre630,pre645,pre700,am,early,mid,pm}.plist`). Times follow the **Mac’s local clock** (not `DAILY_JOBS_TZ`, which only affects the pivot report date inside Python).

Keep the repo **outside Desktop/Documents/Downloads** (e.g. `~/Projects/Stocks`) so `launchd` is not blocked by macOS privacy (`Operation not permitted`).

The script **exits immediately** (no Playwright, no `run_daily_episodal_jobs.py`) unless **all** of these are true:

- **Monday–Friday** (Mac **local** date), and
- This **slot’s** success marker does **not** already contain **today’s** `YYYYMMDD`:
  - **6:00 job** (`pre600`): `output/.daily_episodal_last_ok_pre600`
  - **6:30 job** (`pre630`): `output/.daily_episodal_last_ok_pre630`
  - **6:45 job** (`pre645`): `output/.daily_episodal_last_ok_pre645`
  - **7:00 job** (`pre700`): `output/.daily_episodal_last_ok_pre700`
  - **7:30 job** (`am`): `output/.daily_episodal_last_ok_am`
  - **8:30 job** (`early`): `output/.daily_episodal_last_ok_early`
  - **10:30 job** (`mid`): `output/.daily_episodal_last_ok_mid`
  - **1:30 PM job** (`pm`): `output/.daily_episodal_last_ok_pm`

Each plist passes its slot name so a manual run at noon does not block the 1:30 PM job.

So you can get **up to eight successful batches per calendar day**. After each success, that slot’s marker is written; the other slots can still run later the same day.

**PM → EP watchlist (1:30 PM slot only):** After a successful PM run and digest email, the job appends tickers to **`EP watchlist`** in **`data/Stocks.xlsx`** (kept under the project so launchd can write it without Desktop privacy blocks): **gap-close leaders** (all with **`gap_up_pct` ≥ 15%**, or if fewer than 10, padded to top 10 by **`gap_close_pct`**), then all **Potential Episodal Pivot TRUE or blank**, with AI surge reasons. Columns: **A** ticker, **B** `gap_up_pct`, **C** open (spike day), **D** close (spike day), **E** report date (`DAILY_JOBS_TZ`), **F** `EP` or `Surge`, **G** `gap_close_pct`, **H** reason. Configure with **`EP_WATCHLIST_XLSX`**, **`EP_WATCHLIST_SHEET`**, **`EP_WATCHLIST_ENABLED=0`** to disable. Set **`EP_WATCHLIST_DUAL_WRITE_XLSX=0`** when you retire the spreadsheet and use the warehouse UI only.

### Ticker_Analysis (`data/Stocks.xlsx`)

Reads tickers from the **`Ticker_Analysis`** sheet, fills spike/status/metrics from **Yahoo Finance** (`yfinance`), and uses **Gemini** for VCP / Episodic Pivot labels (`config/gemini.yaml` → `ticker_analysis`).

```bash
python run_ticker_analysis.py              # all tickers on the sheet
python run_ticker_analysis.py --ticker WKC # one symbol
python run_ticker_analysis.py --max-tickers 5
python run_ticker_analysis.py --llm-matrix config/ticker_analysis_llm_matrix.yaml
python run_ticker_analysis.py --ensure-sheet   # create tab + import tickers from Stocks.ods if new
```

**Web UI (LLM step matrix):** choose which status×step combinations call Gemini, then run the batch:

```bash
streamlit run app/ticker_analysis_runner.py
```

Settings: `config/ticker_analysis.yaml` (`spreadsheet_path: data/Stocks.xlsx`, `spike_min_pct: 10`, etc.). Override path with `TICKER_ANALYSIS_XLSX` in `.env`. LLM matrix defaults: `config/ticker_analysis_llm_matrix.yaml` (editable in the Streamlit UI).

`Ticker_Analysis` columns include:

- `Status` – `Wait_SURGING`, `Wait_PRICE_FALLING`, `WAIT_IN_RANGE`, or `Swing lost` from post-spike bands. **Swing lost** when drawdown from the spike-day high is at least the spike day’s % gain and price is below `swing_lost_min_above_pre_spike_pct` (default 8%) above the pre-spike close (`config/ticker_analysis.yaml`). After each batch run, tickers classified **Swing lost** are **moved** (same columns) from `Ticker_Analysis` to the **`Swing lost`** tab (`swing_lost_sheet_name` in config) so they are not scanned again.
- `VCP?` – Gemini label from **post-spike** bars (when enabled in the matrix for that status).
- `EP?` – Gemini label for whether the **spike session** (`Recent spike date`) qualifies as an Episodic Pivot (when enabled).
- `Price stabilized?` – deterministic: `Yes` if the last 2 session closes are within a 3% band of their midpoint (`stabilize_pct` / `stabilize_sessions` in config). Does not gate LLM; the matrix does.
- `Entry setup?` – `VCP`, `EP`, or `VCP+EP` when the corresponding entry step is enabled and Gemini marks entry as Yes. Updated only when an entry step runs; otherwise the cell is left unchanged.
- **Gemini steps** are controlled per status in `config/ticker_analysis_llm_matrix.yaml` or the Streamlit matrix (VCP pattern, EP on spike day, VCP entry, delayed EP entry). Enabled steps for a ticker are evaluated in **one Gemini call** per ticker (`requested_steps` in the prompt). Unchecked steps are omitted from that call and leave existing cells unchanged.

### DuckDB warehouse and dashboard

Daily batches ingest each episodal pivot workbook into **`data/warehouse/stocks.duckdb`** (path: **`WAREHOUSE_PATH`**). Tables: daily **bars**, **snapshots** (pivot metrics + JSON for evolving fields), **watchlist events**, **user notes**, **ingest runs**. PM watchlist rows are written to the DB; Excel dual-write is controlled by **`EP_WATCHLIST_DUAL_WRITE_XLSX`** (default `1`).

**One-time setup:**

```bash
pip install -r requirements.txt
python scripts/init_warehouse.py
python scripts/import_stocks_xlsx.py    # import existing EP watchlist from Stocks.xlsx
```

**Review and filter (local web UI):**

```bash
streamlit run app/dashboard.py
```

Pages: Watchlist (filters), Snapshots (latest pivot per symbol), Symbol chart (Plotly candles + event markers), Notes (view/edit), **Run pipeline** (on-demand full episodal batch: screener, pivot, email, EP watchlist).

**On-demand full pipeline (same as scheduled jobs, from UI):**

```bash
streamlit run app/dashboard.py          # sidebar → Run pipeline
streamlit run app/ticker_analysis_runner.py   # sidebar → Daily pipeline
# or CLI:
python run_daily_episodal_jobs.py --manual
```

Manual runs use `--manual` / UI defaults: skip launchd slot markers and append **EP watchlist** with PM rules. Choose a **report date** in the UI (or `--date YYYYMMDD` on CLI); for past dates, uncheck **Run Robinhood screener** and use an existing `data/robinhood_screener_YYYYMMDD*` file.

**Design documentation (MS Word):** `docs/Stocks_Data_Warehouse_Design.docx` — regenerate with `python scripts/generate_warehouse_design_doc.py`.

**Unlock retry (one per slot per day):** If a **scheduled** run fails (e.g. Mac was locked and Chromium could not load Robinhood), the launch script records `output/.daily_episodal_retry_pending_<slot>`. A separate agent (`com.stocks.dailyepisodal.retry`) polls every **2 minutes**; when the screen is **unlocked** and the slot has not succeeded today, it runs that slot **once** more (`unlock-retry` in `output/.daily_episodal_launch.log`). Lock detection treats the Mac as unlocked if **any** `CGSSessionScreenIsLocked` line is `No`, or if `ioreg` returns no lines (so launchd does not block forever). Pending slots are retried in order **pm → mid → early → am → pre700 → pre645 → pre630 → pre600**. While locked with pending work, `retry_skip reason=screen_locked` is logged at most every 10 minutes. A second failure the same day does not auto-retry again until the next weekday’s scheduled time.

**Tune times:** edit **`Hour`** / **`Minute`** in the matching **`scripts/com.stocks.dailyepisodal.*.plist`**. Reload launchd after changes (see below).

**One-time setup (do these in order):**

1. **Python env** – From the project folder: `python3 -m venv .venv`, `source .venv/bin/activate`, `pip install -r requirements.txt`, `playwright install chromium`.
2. **`.env` file** – `cp .env.example .env` and edit it:
   - Fill **`SMTP_*`** and **`DAILY_REPORT_EMAIL_TO`** so the daily script can send mail (see `.env.example` for how Gmail “App password” works—it is **not** your normal Gmail login password).
   - Optional: **`SCHEDULED_SCREENER_WAIT_SECONDS`** (default `120`), **`DAILY_JOBS_TZ`** (default `America/New_York` for the `YYYYMMDD` used in filenames and the pivot report).
3. **Paths in the plists** – Open each `scripts/com.stocks.dailyepisodal.*.plist` and set **`ProgramArguments`** and **`WorkingDirectory`** to **your** full project path.
4. **Launch script executable** – `chmod +x scripts/run_daily_episodal_launch.sh`
5. **Install the Launch Agent** – Copy the plist into your user LaunchAgents folder and load it:

```bash
for slot in pre600 pre630 pre645 pre700 am early mid pm; do
  cp "scripts/com.stocks.dailyepisodal.${slot}.plist" ~/Library/LaunchAgents/
  launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.${slot}.plist
done
cp scripts/com.stocks.dailyepisodal.retry.plist ~/Library/LaunchAgents/
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.retry.plist
# If you previously used the combined agent, remove it:
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.plist 2>/dev/null || true
rm -f ~/Library/LaunchAgents/com.stocks.dailyepisodal.plist
```

6. **Smoke test (optional)** – While logged in: `source .venv/bin/activate` then `python run_daily_episodal_jobs.py --manual` (skips slot markers, enables EP watchlist) or use **Run pipeline** in the Streamlit dashboard.

**Logs:** `~/Library/Logs/com.stocks.dailyepisodal.{pre600,pre630,pre645,pre700,am,early,mid,pm,retry}.{out,err}.log` and `output/.daily_episodal_launch.log` (skip/start/fail/unlock-retry lines).

**Reload after edits** (use your real project path; do not copy a `…` placeholder):

```bash
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.plist 2>/dev/null || true
for slot in pre600 pre630 pre645 pre700 am early mid pm; do
  launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.${slot}.plist 2>/dev/null || true
  cp "/Users/manohar/Projects/Stocks/scripts/com.stocks.dailyepisodal.${slot}.plist" ~/Library/LaunchAgents/
  launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.${slot}.plist
done
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.retry.plist 2>/dev/null || true
cp "/Users/manohar/Projects/Stocks/scripts/com.stocks.dailyepisodal.retry.plist" ~/Library/LaunchAgents/
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.stocks.dailyepisodal.retry.plist
```

**Re-run the same day intentionally** – Delete `output/.daily_episodal_last_ok_pre600`, `_pre630`, `_pre645`, `_pre700`, `_am`, `_early`, `_mid`, and/or `_pm` for the slot you want to retry, or run `python run_daily_episodal_jobs.py --manual` / **Run pipeline** in the UI (does not block scheduled slots when “Skip launchd success marker” is checked).

**Later on a cloud VM:** You can run the same `python run_daily_episodal_jobs.py` on a schedule (e.g. cron). Email and env vars stay the same; the hard part is the **headed Robinhood browser**—cloud servers usually need a different approach (virtual display, or exporting data without this Playwright flow).

Not financial advice.

### Workflow (run `python main.py`)

2. **Read tickers** – Reads the latest `data/*.xlsx` tickers file (unless overridden in config or `main.py --portal` / `--date`).
3. **Stock Rules Analyzer** – For each ticker, calls the Gemini model once with `config/prompts/stock_analyzer.txt` and the scoring rubric. Builds per-rule scores and a total score per ticker.
4. **Excel output** – Writes an Excel file to `output/` whose base name matches the input tickers Excel (e.g. `data/kiplinger_2026-03-04.xlsx` → `output/kiplinger_2026-03-04.xlsx`), sorted by total score (largest to smallest).

## Setup

### 1. Install dependencies

```bash
cd ~/Projects/Stocks
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. API key

Copy the example env file and add your Gemini API key:

```bash
cp .env.example .env
```

Edit `.env` and set:

```
GEMINI_API_KEY=your_api_key_here
```

Get an API key from [Google AI Studio](https://aistudio.google.com/apikey).

### 3. Scoring rubric

Edit `config/prompts/scoring_rubric.txt` with your rules and scoring instructions. The Stock Rules Analyzer prompt is `config/prompts/stock_analyzer.txt` (see `config/gemini.yaml` for overrides).

## Run

**Offline (Step 1):** Run the scraper to produce tickers CSV:

```bash
python run_scraper.py
```

**Workflow:** From the project root:

```bash
python main.py
```

Output: the Excel file in `output/` whose base name matches the input tickers Excel (e.g. `output/kiplinger_2026-03-04.xlsx`) – all tickers evaluated and sorted by total score (descending).

## Configuration

| File | Purpose |
|------|--------|
| `config/workflow.yaml` | Output dir, optional `tickers_excel_path` (default: latest `data/*.xlsx`) |
| `config/scraper.yaml` | Kiplinger URL, timeout, retries (for `run_scraper.py`) |
| `config/gemini.yaml` | Prompt paths, feature flags, delays (model: Ticker Analysis UI → `~/.cache/stocks/ui_preferences.json`, default Gemma 4 31B) |
| `config/prompts/stock_analyzer.txt` | Stock Rules Analyzer (one ticker per call) |
| `config/prompts/scoring_rubric.txt` | Rules and scoring guidance for the analyzer |

## Project structure

```
Stocks/
├── config/
│   ├── gemini.yaml
│   ├── rules_manifest.yaml
│   ├── scraper.yaml
│   ├── workflow.yaml
│   └── prompts/
│       ├── ticker_extractor.txt
│       ├── financial_copilot.txt
│       ├── stock_analyzer.txt
│       ├── scoring_rubric.txt
│       └── vinani_analyzer.txt
├── output/
├── src/
│   ├── config_loader.py
│   ├── gemini_client.py
│   ├── scraper/
│   │   ├── kiplinger.py
│   │   └── robinhood_screener.py
│   ├── gems/
│   │   ├── ticker_extractor.py
│   │   ├── financial_copilot.py
│   │   ├── stock_analyzer.py
│   │   └── vinani_analyzer.py
│   ├── workflow/
│   │   └── orchestrator.py
│   └── report/
│       └── generator.py
├── main.py
├── run_robinhood_screener.py
├── requirements.txt
└── README.md
```

## Requirements

- Python 3.10+
- Valid `GEMINI_API_KEY` in `.env`
