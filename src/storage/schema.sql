-- DuckDB warehouse schema for Stocks project

CREATE TABLE IF NOT EXISTS symbols (
    symbol VARCHAR PRIMARY KEY,
    yahoo_symbol VARCHAR,
    company_name VARCHAR,
    active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT now(),
    updated_at TIMESTAMP DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bars_daily (
    symbol VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    source VARCHAR NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    volume BIGINT,
    PRIMARY KEY (symbol, trade_date, source)
);

CREATE TABLE IF NOT EXISTS ticker_snapshots (
    symbol VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    run_id VARCHAR NOT NULL,
    captured_at TIMESTAMP DEFAULT now(),
    source_slot VARCHAR,
    company_name VARCHAR,
    gap_up_pct DOUBLE,
    gap_close_pct DOUBLE,
    last_open DOUBLE,
    last_close DOUBLE,
    potential_episodal_pivot BOOLEAN,
    volume_vs_ma20_ratio DOUBLE,
    metrics_json VARCHAR,
    PRIMARY KEY (symbol, trade_date, run_id)
);

CREATE TABLE IF NOT EXISTS watchlist_events (
    symbol VARCHAR NOT NULL,
    event_date DATE NOT NULL,
    source_slot VARCHAR NOT NULL DEFAULT 'pm',
    kind VARCHAR,
    gap_up_pct DOUBLE,
    open_price DOUBLE,
    close_price DOUBLE,
    gap_close_pct DOUBLE,
    reason VARCHAR,
    created_at TIMESTAMP DEFAULT now(),
    PRIMARY KEY (symbol, event_date, source_slot)
);

CREATE TABLE IF NOT EXISTS user_notes (
    symbol VARCHAR NOT NULL,
    note_date DATE,
    catalyst VARCHAR,
    pullback VARCHAR,
    rating VARCHAR,
    shape VARCHAR,
    notes VARCHAR,
    updated_at TIMESTAMP DEFAULT now(),
    PRIMARY KEY (symbol, note_date)
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    run_id VARCHAR PRIMARY KEY,
    source_slot VARCHAR,
    pivot_path VARCHAR,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    status VARCHAR,
    symbols_count INTEGER,
    snapshots_count INTEGER,
    bars_count INTEGER,
    watchlist_count INTEGER,
    error_message VARCHAR
);

CREATE INDEX IF NOT EXISTS idx_bars_daily_symbol_date ON bars_daily (symbol, trade_date);
CREATE INDEX IF NOT EXISTS idx_snapshots_trade_date ON ticker_snapshots (trade_date);
CREATE INDEX IF NOT EXISTS idx_watchlist_event_date ON watchlist_events (event_date);
CREATE INDEX IF NOT EXISTS idx_user_notes_symbol ON user_notes (symbol);
