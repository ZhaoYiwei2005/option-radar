"""Environment configuration and default strategy settings for Options Radar."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Load backend/.env if present (never overrides already-set env vars)
_BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(_BACKEND_DIR / ".env", override=False)

APP_VERSION = "1.0.0"

DEFAULT_WATCHLIST: list[str] = [
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AVGO",
    "AMD",
    "PLTR",
    "MSTR",
    "COIN",
    "NFLX",
    "CRM",
    "ORCL",
    "MU",
    "QCOM",
    "ARM",
    "SMCI",
    "CRWD",
    "PANW",
    "SHOP",
    "UBER",
    "SNOW",
    "HOOD",
    "RKLB",
    "ALAB",
    "NBIS",
    "ANT",
    "QQQ",
    "SPY",
]

DEFAULT_SETTINGS: dict[str, Any] = {
    # Account & Risk Sizing
    "starting_capital": 100000.0,
    "risk_per_trade_pct": 2.0,
    "max_open_risk_pct": 20.0,
    "max_contracts_cap": 25,
    # Option Structure & Holding Window
    "dte_min": 28,
    "dte_max": 45,
    "max_hold_trading_days": 10,
    "min_dte_exit": 14,
    # Exit & Stop Rules
    "stock_stop_buffer_pct": 0.5,  # 0.5% => 1.005 for bearish, 0.995 for bullish
    "option_stop_pct": 40.0,       # -40% hard stop on spread cost basis
    "tp_max_profit_pct": 35.0,     # take profit at +35% ROI on spread cost basis
    "eod_close_mode": "WEAK_ONLY", # 'OFF' | 'WEAK_ONLY' | 'ALL' (15:50 ET check)
    "eod_keep_winner_min_roi_pct": 10.0,  # in WEAK_ONLY mode, keep overnight only if ROI >= +10%
    # Slippage & Fee Model
    "slippage_per_leg": 0.03,
    "fee_per_leg": 0.52,
    # Scanner Thresholds
    "min_rs_vs_qqq_pct": 2.0,
    "min_rvol": 1.3,
    "min_leg_oi": 300,
    "max_leg_spread_pct": 15.0,
    "min_debit_pct_of_width": 25.0,
    "max_debit_pct_of_width": 46.0,
    "max_candidates_per_scan": 6,
    "earnings_filter_enabled": True,
    "earnings_blackout_days": 7,
    # Universe & Operations
    "watchlist": DEFAULT_WATCHLIST,
    "data_provider": os.getenv("DATA_PROVIDER", "yfinance").strip().lower() or "yfinance",
    "scheduler_enabled": True,
    "webhook_url": "",
}


@dataclass(frozen=True)
class RuntimeConfig:
    api_token: str
    allowed_origins: list[str]
    db_path: str
    default_provider: str
    enable_scheduler: bool
    log_level: str

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        raw_origins = os.getenv(
            "ALLOWED_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080",
        )
        origins = [o.strip().rstrip("/") for o in raw_origins.split(",") if o.strip()]
        db_path = os.getenv("DB_PATH", str(_BACKEND_DIR / "data" / "options_radar.db"))
        token = os.getenv("RADAR_API_TOKEN", "dev-radar-token-change-me").strip()
        provider = os.getenv("DATA_PROVIDER", "yfinance").strip().lower()
        if provider not in {"yfinance", "mock"}:
            provider = "yfinance"
        enable_scheduler = os.getenv("ENABLE_SCHEDULER", "true").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        return cls(
            api_token=token,
            allowed_origins=origins,
            db_path=db_path,
            default_provider=provider,
            enable_scheduler=enable_scheduler,
            log_level=log_level,
        )
