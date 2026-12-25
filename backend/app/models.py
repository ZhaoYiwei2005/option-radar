"""Pydantic request and response schemas for Options Radar REST API."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class ScanRunRequest(BaseModel):
    provider: Optional[Literal["yfinance", "mock"]] = None


class ExecuteCandidateRequest(BaseModel):
    mode: Literal["PAPER", "LIVE_SYNC"] = "PAPER"
    contracts: Optional[int] = Field(default=None, ge=1, le=500)
    actual_entry_price: Optional[float] = Field(default=None, gt=0)
    stock_stop_price: Optional[float] = Field(default=None, gt=0)
    option_stop_pct: Optional[float] = Field(default=None, gt=0, le=100)
    tp_max_profit_pct: Optional[float] = Field(default=None, gt=0, le=500)
    max_hold_trading_days: Optional[int] = Field(default=None, ge=1, le=60)
    min_dte_exit: Optional[int] = Field(default=None, ge=0, le=60)
    notes: Optional[str] = Field(default=None, max_length=1000)


class SkipCandidateRequest(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=1000)


class ClosePositionRequest(BaseModel):
    actual_exit_price: Optional[float] = Field(default=None, ge=0)
    notes: Optional[str] = Field(default=None, max_length=1000)


class UpdatePositionRulesRequest(BaseModel):
    stock_stop_price: Optional[float] = Field(default=None, gt=0)
    option_stop_pct: Optional[float] = Field(default=None, gt=0, le=100)
    tp_max_profit_pct: Optional[float] = Field(default=None, gt=0, le=500)
    max_hold_trading_days: Optional[int] = Field(default=None, ge=1, le=60)
    min_dte_exit: Optional[int] = Field(default=None, ge=0, le=60)
    notes: Optional[str] = Field(default=None, max_length=1000)


class MockStepRequest(BaseModel):
    action: Literal["advance_day", "shock", "reset", "empty_scan_mode", "eod_close"] = "advance_day"
    days: int = Field(default=1, ge=1, le=30)
    symbol: Optional[str] = None
    pct_change: Optional[float] = Field(default=None, ge=-60.0, le=100.0)
    empty_scan: Optional[bool] = None
    auto_refresh: bool = True


class SettingsUpdateRequest(BaseModel):
    starting_capital: Optional[float] = Field(default=None, gt=0)
    risk_per_trade_pct: Optional[float] = Field(default=None, gt=0, le=50)
    max_open_risk_pct: Optional[float] = Field(default=None, gt=0, le=100)
    max_contracts_cap: Optional[int] = Field(default=None, ge=1, le=500)
    dte_min: Optional[int] = Field(default=None, ge=7, le=180)
    dte_max: Optional[int] = Field(default=None, ge=14, le=365)
    max_hold_trading_days: Optional[int] = Field(default=None, ge=1, le=60)
    min_dte_exit: Optional[int] = Field(default=None, ge=0, le=60)
    stock_stop_buffer_pct: Optional[float] = Field(default=None, ge=0, le=10)
    option_stop_pct: Optional[float] = Field(default=None, gt=0, le=100)
    tp_max_profit_pct: Optional[float] = Field(default=None, gt=0, le=500)
    eod_close_mode: Optional[Literal["OFF", "WEAK_ONLY", "ALL"]] = None
    eod_keep_winner_min_roi_pct: Optional[float] = Field(default=None, ge=-50, le=200)
    slippage_per_leg: Optional[float] = Field(default=None, ge=0, le=2)
    fee_per_leg: Optional[float] = Field(default=None, ge=0, le=20)
    min_rs_vs_qqq_pct: Optional[float] = Field(default=None, ge=0.1, le=20)
    min_rvol: Optional[float] = Field(default=None, ge=0.1, le=20)
    min_leg_oi: Optional[int] = Field(default=None, ge=0)
    max_leg_spread_pct: Optional[float] = Field(default=None, gt=0, le=100)
    min_debit_pct_of_width: Optional[float] = Field(default=None, gt=0, le=90)
    max_debit_pct_of_width: Optional[float] = Field(default=None, gt=0, le=95)
    max_candidates_per_scan: Optional[int] = Field(default=None, ge=1, le=30)
    earnings_filter_enabled: Optional[bool] = None
    earnings_blackout_days: Optional[int] = Field(default=None, ge=0, le=30)
    watchlist: Optional[list[str]] = None
    data_provider: Optional[Literal["yfinance", "mock"]] = None
    scheduler_enabled: Optional[bool] = None
    webhook_url: Optional[str] = Field(default=None, max_length=500)
    apply_to_open_positions: bool = False
