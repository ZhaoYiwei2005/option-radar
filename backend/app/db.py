"""SQLite WAL database initialization and repository layer."""

from __future__ import annotations

import copy
import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from app.config import DEFAULT_SETTINGS

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_time_utc TEXT NOT NULL,
    market_date_et TEXT NOT NULL,
    provider TEXT NOT NULL,
    trigger_type TEXT NOT NULL,
    qqq_price REAL,
    qqq_chg_pct REAL,
    spy_price REAL,
    spy_chg_pct REAL,
    universe_size INTEGER NOT NULL,
    candidates_found INTEGER NOT NULL,
    status TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_run_id INTEGER NOT NULL REFERENCES scan_runs(id),
    market_date_et TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    strategy TEXT NOT NULL,
    score REAL NOT NULL,
    spot_price REAL NOT NULL,
    day_chg_pct REAL NOT NULL,
    rs_vs_qqq_pct REAL NOT NULL,
    rvol REAL,
    vwap REAL,
    day_high REAL,
    day_low REAL,
    earnings_date TEXT,
    rationale_json TEXT NOT NULL,
    expiration TEXT NOT NULL,
    dte INTEGER NOT NULL,
    long_strike REAL NOT NULL,
    short_strike REAL NOT NULL,
    width REAL NOT NULL,
    long_bid REAL,
    long_ask REAL,
    long_mid REAL,
    long_iv REAL,
    long_oi INTEGER,
    short_bid REAL,
    short_ask REAL,
    short_mid REAL,
    short_iv REAL,
    short_oi INTEGER,
    spread_mid REAL NOT NULL,
    spread_bid REAL,
    spread_ask REAL,
    debit_pct_of_width REAL NOT NULL,
    recommended_contracts INTEGER NOT NULL,
    per_spread_max_loss REAL NOT NULL,
    per_spread_max_profit REAL NOT NULL,
    rr_ratio REAL NOT NULL,
    breakeven REAL NOT NULL,
    invalidation_price REAL NOT NULL,
    sizing_warning TEXT,
    decision TEXT NOT NULL DEFAULT 'PENDING',
    decided_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id INTEGER REFERENCES candidates(id),
    is_shadow INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'PAPER',
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    strategy TEXT NOT NULL,
    expiration TEXT NOT NULL,
    long_strike REAL NOT NULL,
    short_strike REAL NOT NULL,
    width REAL NOT NULL,
    contracts INTEGER NOT NULL,
    entry_time_utc TEXT NOT NULL,
    entry_date_et TEXT NOT NULL,
    entry_spot REAL NOT NULL,
    entry_debit REAL NOT NULL,
    entry_fees REAL NOT NULL,
    total_cost_basis REAL NOT NULL,
    max_profit_total REAL NOT NULL,
    stock_stop_price REAL NOT NULL,
    option_stop_pct REAL NOT NULL,
    tp_max_profit_pct REAL NOT NULL,
    max_hold_trading_days INTEGER NOT NULL,
    min_dte_exit INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    last_updated_utc TEXT,
    current_spot REAL,
    current_spread_mid REAL,
    current_spread_conservative REAL,
    remaining_dte INTEGER,
    trading_days_held INTEGER NOT NULL DEFAULT 0,
    unrealized_pnl REAL NOT NULL DEFAULT 0.0,
    unrealized_pct REAL NOT NULL DEFAULT 0.0,
    is_quote_stale INTEGER NOT NULL DEFAULT 0,
    exit_time_utc TEXT,
    exit_date_et TEXT,
    exit_spot REAL,
    exit_price REAL,
    exit_fees REAL,
    exit_reason TEXT,
    realized_pnl REAL,
    realized_pct REAL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_time_utc TEXT NOT NULL,
    market_date_et TEXT NOT NULL,
    cash REAL NOT NULL,
    open_market_value REAL NOT NULL,
    total_equity REAL NOT NULL,
    realized_pnl_cum REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    open_risk_used REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at_utc TEXT NOT NULL,
    level TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    related_id INTEGER,
    is_read INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_candidates_date_decision
    ON candidates(market_date_et, decision);
CREATE INDEX IF NOT EXISTS idx_positions_status_shadow
    ON positions(status, is_shadow);
CREATE INDEX IF NOT EXISTS idx_notifications_read_created
    ON notifications(is_read, created_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_equity_snapshots_date
    ON equity_snapshots(market_date_et);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thread-safe SQLite WAL repository."""

    def __init__(self, db_path: str, initial_provider: Optional[str] = None) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            db_path,
            timeout=30.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db(initial_provider=initial_provider)

    def _init_db(self, initial_provider: Optional[str] = None) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(SCHEMA_SQL)
            # Seed missing default settings without overwriting existing user preferences
            now = utc_now_iso()
            defaults = copy.deepcopy(DEFAULT_SETTINGS)
            if initial_provider in {"yfinance", "mock"}:
                defaults["data_provider"] = initial_provider
            existing = {
                row["key"]
                for row in self._conn.execute("SELECT key FROM settings").fetchall()
            }
            for key, value in defaults.items():
                if key not in existing:
                    self._conn.execute(
                        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (key, json.dumps(value), now),
                    )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        for row in rows:
            try:
                merged[row["key"]] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                logger.warning("Invalid JSON in settings for key %s", row["key"])
        return merged

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            for key, value in patch.items():
                if key == "watchlist" and isinstance(value, list):
                    # Normalize uppercase unique tickers preserving order
                    seen: set[str] = set()
                    cleaned: list[str] = []
                    for sym in value:
                        s = str(sym).strip().upper()
                        if s and s not in seen:
                            seen.add(s)
                            cleaned.append(s)
                    value = cleaned
                self._conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(value), now),
                )
            self._conn.commit()
        return self.get_settings()

    # ------------------------------------------------------------------
    # Scan Runs
    # ------------------------------------------------------------------
    def create_scan_run(
        self,
        *,
        run_time_utc: str,
        market_date_et: str,
        provider: str,
        trigger_type: str,
        universe_size: int,
        qqq_price: Optional[float] = None,
        qqq_chg_pct: Optional[float] = None,
        spy_price: Optional[float] = None,
        spy_chg_pct: Optional[float] = None,
        candidates_found: int = 0,
        status: str = "SUCCESS",
        note: Optional[str] = None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO scan_runs (
                    run_time_utc, market_date_et, provider, trigger_type,
                    qqq_price, qqq_chg_pct, spy_price, spy_chg_pct,
                    universe_size, candidates_found, status, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_time_utc,
                    market_date_et,
                    provider,
                    trigger_type,
                    qqq_price,
                    qqq_chg_pct,
                    spy_price,
                    spy_chg_pct,
                    universe_size,
                    candidates_found,
                    status,
                    note,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_scan_run(
        self,
        scan_run_id: int,
        *,
        qqq_price: Optional[float] = None,
        qqq_chg_pct: Optional[float] = None,
        spy_price: Optional[float] = None,
        spy_chg_pct: Optional[float] = None,
        candidates_found: int = 0,
        status: str = "SUCCESS",
        note: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE scan_runs
                SET qqq_price = ?, qqq_chg_pct = ?, spy_price = ?, spy_chg_pct = ?,
                    candidates_found = ?, status = ?, note = ?
                WHERE id = ?
                """,
                (
                    qqq_price,
                    qqq_chg_pct,
                    spy_price,
                    spy_chg_pct,
                    candidates_found,
                    status,
                    note,
                    scan_run_id,
                ),
            )
            self._conn.commit()

    def get_latest_scan_run(self) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def list_scan_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Candidates
    # ------------------------------------------------------------------
    def expire_pending_candidates_for_date(self, market_date_et: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE candidates
                SET decision = 'EXPIRED', decided_at = ?
                WHERE market_date_et = ? AND decision = 'PENDING'
                """,
                (utc_now_iso(), market_date_et),
            )
            self._conn.commit()
            return cur.rowcount

    def insert_candidate(self, data: dict[str, Any]) -> dict[str, Any]:
        cols = [
            "scan_run_id",
            "market_date_et",
            "symbol",
            "direction",
            "strategy",
            "score",
            "spot_price",
            "day_chg_pct",
            "rs_vs_qqq_pct",
            "rvol",
            "vwap",
            "day_high",
            "day_low",
            "earnings_date",
            "rationale_json",
            "expiration",
            "dte",
            "long_strike",
            "short_strike",
            "width",
            "long_bid",
            "long_ask",
            "long_mid",
            "long_iv",
            "long_oi",
            "short_bid",
            "short_ask",
            "short_mid",
            "short_iv",
            "short_oi",
            "spread_mid",
            "spread_bid",
            "spread_ask",
            "debit_pct_of_width",
            "recommended_contracts",
            "per_spread_max_loss",
            "per_spread_max_profit",
            "rr_ratio",
            "breakeven",
            "invalidation_price",
            "sizing_warning",
            "decision",
            "decided_at",
            "created_at",
        ]
        placeholders = ", ".join(["?"] * len(cols))
        values = [data.get(c) for c in cols]
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO candidates ({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )
            cid = int(cur.lastrowid)
            self._conn.commit()
        return self.get_candidate(cid)  # type: ignore[return-value]

    @staticmethod
    def _decode_candidate(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["rationale"] = json.loads(d.get("rationale_json") or "[]")
        except json.JSONDecodeError:
            d["rationale"] = []
        return d

    def get_candidate(self, candidate_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
        return self._decode_candidate(row) if row else None

    def list_candidates(
        self,
        *,
        market_date_et: Optional[str] = None,
        direction: Optional[str] = None,
        decision: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if market_date_et:
            clauses.append("market_date_et = ?")
            params.append(market_date_et)
        if direction and direction != "ALL":
            clauses.append("direction = ?")
            params.append(direction)
        if decision and decision != "ALL":
            clauses.append("decision = ?")
            params.append(decision)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM candidates
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_candidate(r) for r in rows]

    def update_candidate_decision(
        self, candidate_id: int, decision: str
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            self._conn.execute(
                "UPDATE candidates SET decision = ?, decided_at = ? WHERE id = ?",
                (decision, utc_now_iso(), candidate_id),
            )
            self._conn.commit()
        return self.get_candidate(candidate_id)

    # ------------------------------------------------------------------
    # Positions
    # ------------------------------------------------------------------
    def insert_position(self, data: dict[str, Any]) -> dict[str, Any]:
        cols = [
            "candidate_id",
            "is_shadow",
            "mode",
            "symbol",
            "direction",
            "strategy",
            "expiration",
            "long_strike",
            "short_strike",
            "width",
            "contracts",
            "entry_time_utc",
            "entry_date_et",
            "entry_spot",
            "entry_debit",
            "entry_fees",
            "total_cost_basis",
            "max_profit_total",
            "stock_stop_price",
            "option_stop_pct",
            "tp_max_profit_pct",
            "max_hold_trading_days",
            "min_dte_exit",
            "status",
            "last_updated_utc",
            "current_spot",
            "current_spread_mid",
            "current_spread_conservative",
            "remaining_dte",
            "trading_days_held",
            "unrealized_pnl",
            "unrealized_pct",
            "is_quote_stale",
            "notes",
        ]
        placeholders = ", ".join(["?"] * len(cols))
        values = [data.get(c) for c in cols]
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO positions ({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )
            pid = int(cur.lastrowid)
            self._conn.commit()
        return self.get_position(pid)  # type: ignore[return-value]

    def get_position(self, position_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM positions WHERE id = ?", (position_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_positions(
        self,
        *,
        status: Optional[str] = None,
        is_shadow: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "ALL":
            clauses.append("status = ?")
            params.append(status)
        if is_shadow is not None:
            clauses.append("is_shadow = ?")
            params.append(int(is_shadow))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM positions {where_sql} ORDER BY id DESC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def check_execute_guard(
        self, *, symbol: str, direction: str, market_date_et: str
    ) -> Optional[dict[str, str]]:
        """Enforce max 1 executed position per (symbol, direction) per trading day,
        and block stacking while an OPEN executed position already exists in that direction."""
        sym = symbol.strip().upper()
        dir_norm = direction.strip().upper()
        dir_cn = "做多" if dir_norm == "BULLISH" else "做空"
        with self._lock:
            open_row = self._conn.execute(
                """
                SELECT id, entry_date_et FROM positions
                WHERE is_shadow = 0 AND status = 'OPEN'
                  AND symbol = ? AND direction = ?
                LIMIT 1
                """,
                (sym, dir_norm),
            ).fetchone()
            if open_row:
                if open_row["entry_date_et"] == market_date_et:
                    return {
                        "code": "SAME_DAY_DIRECTION",
                        "badge": "今日同向已开仓",
                        "reason": f"今日已执行过 {sym} {dir_cn}（持仓 #{open_row['id']}），同一交易日每标的同方向最多 1 笔",
                    }
                return {
                    "code": "ACTIVE_POSITION",
                    "badge": "已有同向持仓",
                    "reason": f"当前仍持有 {sym} {dir_cn} 未平仓位（#{open_row['id']}，{open_row['entry_date_et']} 开仓），平仓前不可重复加仓",
                }

            same_day_row = self._conn.execute(
                """
                SELECT id, status FROM positions
                WHERE is_shadow = 0 AND entry_date_et = ?
                  AND symbol = ? AND direction = ?
                LIMIT 1
                """,
                (market_date_et, sym, dir_norm),
            ).fetchone()
            if same_day_row:
                return {
                    "code": "SAME_DAY_DIRECTION",
                    "badge": "今日同向已开仓",
                    "reason": f"今日已执行过 {sym} {dir_cn}（#{same_day_row['id']} 已平仓），同一交易日每标的同方向最多 1 笔",
                }
        return None

    def update_position_mark(
        self,
        position_id: int,
        *,
        last_updated_utc: str,
        current_spot: float,
        current_spread_mid: float,
        current_spread_conservative: float,
        remaining_dte: int,
        trading_days_held: int,
        unrealized_pnl: float,
        unrealized_pct: float,
        is_quote_stale: int = 0,
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            self._conn.execute(
                """
                UPDATE positions
                SET last_updated_utc = ?,
                    current_spot = ?,
                    current_spread_mid = ?,
                    current_spread_conservative = ?,
                    remaining_dte = ?,
                    trading_days_held = ?,
                    unrealized_pnl = ?,
                    unrealized_pct = ?,
                    is_quote_stale = ?
                WHERE id = ?
                """,
                (
                    last_updated_utc,
                    current_spot,
                    current_spread_mid,
                    current_spread_conservative,
                    remaining_dte,
                    trading_days_held,
                    unrealized_pnl,
                    unrealized_pct,
                    is_quote_stale,
                    position_id,
                ),
            )
            self._conn.commit()
        return self.get_position(position_id)

    def close_position(
        self,
        position_id: int,
        *,
        exit_time_utc: str,
        exit_date_et: str,
        exit_spot: float,
        exit_price: float,
        exit_fees: float,
        exit_reason: str,
        realized_pnl: float,
        realized_pct: float,
        remaining_dte: int,
        trading_days_held: int,
        current_spread_mid: float,
        current_spread_conservative: float,
        notes: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            existing = self.get_position(position_id)
            if not existing:
                return None
            final_notes = existing.get("notes")
            if notes is not None:
                final_notes = notes
            self._conn.execute(
                """
                UPDATE positions
                SET status = 'CLOSED',
                    last_updated_utc = ?,
                    current_spot = ?,
                    current_spread_mid = ?,
                    current_spread_conservative = ?,
                    remaining_dte = ?,
                    trading_days_held = ?,
                    unrealized_pnl = 0.0,
                    unrealized_pct = 0.0,
                    is_quote_stale = 0,
                    exit_time_utc = ?,
                    exit_date_et = ?,
                    exit_spot = ?,
                    exit_price = ?,
                    exit_fees = ?,
                    exit_reason = ?,
                    realized_pnl = ?,
                    realized_pct = ?,
                    notes = ?
                WHERE id = ?
                """,
                (
                    exit_time_utc,
                    exit_spot,
                    current_spread_mid,
                    current_spread_conservative,
                    remaining_dte,
                    trading_days_held,
                    exit_time_utc,
                    exit_date_et,
                    exit_spot,
                    exit_price,
                    exit_fees,
                    exit_reason,
                    realized_pnl,
                    realized_pct,
                    final_notes,
                    position_id,
                ),
            )
            self._conn.commit()
        return self.get_position(position_id)

    def update_position_rules(
        self, position_id: int, updates: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        allowed = {
            "stock_stop_price",
            "option_stop_pct",
            "tp_max_profit_pct",
            "max_hold_trading_days",
            "min_dte_exit",
            "notes",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not filtered:
            return self.get_position(position_id)
        set_clause = ", ".join(f"{k} = ?" for k in filtered)
        params = list(filtered.values()) + [position_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE positions SET {set_clause} WHERE id = ?",
                params,
            )
            self._conn.commit()
        return self.get_position(position_id)

    def sync_open_positions_rules(self, updates: dict[str, Any]) -> int:
        allowed = {
            "option_stop_pct",
            "tp_max_profit_pct",
            "max_hold_trading_days",
            "min_dte_exit",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not filtered:
            return 0
        set_clause = ", ".join(f"{k} = ?" for k in filtered)
        params = list(filtered.values())
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE positions SET {set_clause} WHERE status = 'OPEN'",
                params,
            )
            self._conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------------
    # Equity Snapshots
    # ------------------------------------------------------------------
    def insert_equity_snapshot(
        self,
        *,
        snapshot_time_utc: str,
        market_date_et: str,
        cash: float,
        open_market_value: float,
        total_equity: float,
        realized_pnl_cum: float,
        unrealized_pnl: float,
        open_risk_used: float,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO equity_snapshots (
                    snapshot_time_utc, market_date_et, cash, open_market_value,
                    total_equity, realized_pnl_cum, unrealized_pnl, open_risk_used
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_time_utc,
                    market_date_et,
                    cash,
                    open_market_value,
                    total_equity,
                    realized_pnl_cum,
                    unrealized_pnl,
                    open_risk_used,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_equity_snapshots(self, limit: int = 365) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM equity_snapshots
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    def create_notification(
        self,
        *,
        level: str,
        category: str,
        title: str,
        message: str,
        related_id: Optional[int] = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO notifications (
                    created_at_utc, level, category, title, message, related_id, is_read
                ) VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (now, level, category, title, message, related_id),
            )
            nid = int(cur.lastrowid)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM notifications WHERE id = ?", (nid,)
            ).fetchone()
        item = dict(row)
        self._dispatch_webhook_async(item)
        return item

    def _dispatch_webhook_async(self, item: dict[str, Any]) -> None:
        settings = self.get_settings()
        webhook_url = str(settings.get("webhook_url") or "").strip()
        if not webhook_url or not webhook_url.startswith(("http://", "https://")):
            return

        def _send() -> None:
            try:
                payload = {
                    "text": f"[Options Radar | {item['level']}] {item['title']}\n{item['message']}",
                    "content": f"**[{item['level']}] {item['title']}**\n{item['message']}",
                    "event": item,
                }
                httpx.post(webhook_url, json=payload, timeout=5.0)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Webhook delivery failed: %s", exc)

        threading.Thread(target=_send, daemon=True).start()

    def list_notifications(
        self, *, limit: int = 50, unread_only: bool = False
    ) -> list[dict[str, Any]]:
        where = "WHERE is_read = 0" if unread_only else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM notifications {where} ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_unread_notifications(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM notifications WHERE is_read = 0"
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def mark_all_notifications_read(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE notifications SET is_read = 1 WHERE is_read = 0"
            )
            self._conn.commit()
            return cur.rowcount

    def mark_notification_read(self, notification_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE notifications SET is_read = 1 WHERE id = ?",
                (notification_id,),
            )
            self._conn.commit()
