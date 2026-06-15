from __future__ import annotations

from pathlib import Path
import sqlite3


def init_db(db_path: str) -> None:
    """Create the Bot1 v3 SQLite schema if it does not exist."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tokens (
              ca TEXT PRIMARY KEY, name TEXT, symbol TEXT,
              first_seen DATETIME, current_liquidity FLOAT, current_mcap FLOAT,
              is_honeypot BOOLEAN, creator_wallet TEXT,
              discovery_source TEXT, tracking_status TEXT
            );
            CREATE TABLE IF NOT EXISTS decisions (
              id TEXT PRIMARY KEY, ca TEXT, source TEXT,
              timestamp DATETIME, tier TEXT,
              probability FLOAT, momentum_score FLOAT,
              decision TEXT, reason TEXT, dex_liquidity FLOAT, dex_market_cap FLOAT,
              honeypot_score FLOAT, whale_concentration_pct FLOAT,
              wallet_diversity FLOAT, tx_velocity FLOAT
            );
            CREATE TABLE IF NOT EXISTS positions (
              id TEXT PRIMARY KEY, ca TEXT, decision_id TEXT,
              entry_time DATETIME, entry_price FLOAT, entry_size_usd FLOAT, tier TEXT,
              peak_price FLOAT, peak_pnl_pct FLOAT, peak_time DATETIME,
              exit_time DATETIME, exit_price FLOAT, final_pnl_pct FLOAT, exit_reason TEXT,
              partial_tps TEXT, remaining_fraction FLOAT
            );
            CREATE TABLE IF NOT EXISTS transactions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ca TEXT, tx_hash TEXT, timestamp_us INTEGER,
              sender TEXT, tx_type TEXT, amount_in FLOAT, amount_out FLOAT,
              price FLOAT, price_impact_pct FLOAT,
              is_dev_wallet BOOLEAN, is_insider_wallet BOOLEAN
            );
            CREATE TABLE IF NOT EXISTS wallet_clusters (
              wallet TEXT PRIMARY KEY, wallet_type TEXT,
              trades INT, wins INT, losses INT,
              avg_roi_pct FLOAT, account_age_days INT, quality_score FLOAT,
              first_seen DATETIME, last_seen DATETIME
            );
            CREATE TABLE IF NOT EXISTS daily_metrics (
              date DATE PRIMARY KEY,
              tier_s_entries INT, tier_a_entries INT,
              tier_s_wins INT, tier_a_wins INT,
              total_pnl_usd FLOAT, realized_pnl FLOAT,
              avg_peak_capture_pct FLOAT, win_rate_pct FLOAT,
              fp_rate_pct FLOAT, fn_count INT,
              signals_received INT, declines INT, timeouts INT
            );
            CREATE TABLE IF NOT EXISTS price_observations (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ca TEXT, observed_at DATETIME,
              price FLOAT, liquidity_usd FLOAT, market_cap_usd FLOAT,
              source TEXT
            );
            CREATE TABLE IF NOT EXISTS auto_grades (
              id TEXT PRIMARY KEY,
              decision_id TEXT UNIQUE,
              ca TEXT, decision TEXT, tier TEXT,
              decision_timestamp DATETIME, graded_at DATETIME,
              classification TEXT, feedback_positive BOOLEAN, feedback_label TEXT,
              score INT, entry_price FLOAT, final_price FLOAT,
              peak_price FLOAT, min_price FLOAT,
              pnl_pct FLOAT, peak_pnl_pct FLOAT, min_pnl_pct FLOAT,
              outcome_window_seconds INT, reason TEXT, payload_json TEXT
            );
            CREATE TABLE IF NOT EXISTS telegram_messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              decision_id TEXT, ca TEXT, phase TEXT,
              chat_id TEXT, message_id INTEGER,
              provider TEXT, sent_at DATETIME,
              edited_at DATETIME, edit_status TEXT, edit_error TEXT,
              parse_mode TEXT,
              payload_json TEXT, message_text TEXT, edit_text TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_transactions_ca_ts ON transactions(ca, timestamp_us);
            CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(timestamp);
            CREATE INDEX IF NOT EXISTS idx_positions_ca ON positions(ca);
            CREATE INDEX IF NOT EXISTS idx_price_observations_ca_ts ON price_observations(ca, observed_at);
            CREATE INDEX IF NOT EXISTS idx_auto_grades_ca ON auto_grades(ca);
            CREATE INDEX IF NOT EXISTS idx_telegram_messages_decision ON telegram_messages(decision_id);
            """
        )
        _ensure_column(conn, "positions", "token_amount", "FLOAT")
        _ensure_column(conn, "positions", "entry_execution_json", "TEXT")
        _ensure_column(conn, "positions", "exit_execution_json", "TEXT")


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
