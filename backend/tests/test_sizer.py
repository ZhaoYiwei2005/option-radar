"""Unit tests for $100,000 account ledger and auto contract sizer."""

from __future__ import annotations

import pytest

from app.engine.sizer import compute_account_summary, compute_recommended_contracts


def test_standard_2pct_sizing_on_100k_account():
    res = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=100000.0,
        open_risk_used=0.0,
        spread_mid=5.40,
        min_leg_oi=2000,
        risk_per_trade_pct=2.0,
        max_open_risk_pct=20.0,
        slippage_per_leg=0.03,
        fee_per_leg=0.52,
    )
    # Effective entry = 5.40 + 0.06 = 5.46 => cost per spread = 546 + 1.04 = $547.04
    # Risk budget = $2,000 => floor(2000 / 547.04) = 3 contracts
    assert res["cost_per_spread"] == pytest.approx(547.04, abs=0.01)
    assert res["risk_budget"] == pytest.approx(2000.0, abs=0.01)
    assert res["contracts"] == 3
    assert res["total_risk"] == pytest.approx(3 * 547.04, abs=0.02)
    assert res["risk_pct_of_equity"] == pytest.approx(1.64, abs=0.02)
    assert res["warning"] is None


def test_portfolio_heat_20pct_cap_blocks_excess_risk():
    # Open risk already at $19,200 out of $20,000 max heat => only $800 remaining
    res = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=80800.0,
        open_risk_used=19200.0,
        spread_mid=5.40,
        min_leg_oi=3000,
        risk_per_trade_pct=2.0,
        max_open_risk_pct=20.0,
    )
    assert res["contracts"] == 1
    assert res["warning"] is None

    # Open risk at $19,800 => remaining heat $200 < $547.04 => 0 contracts + heat warning
    res_full = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=80200.0,
        open_risk_used=19800.0,
        spread_mid=5.40,
        min_leg_oi=3000,
        risk_per_trade_pct=2.0,
        max_open_risk_pct=20.0,
    )
    assert res_full["contracts"] == 0
    assert res_full["warning"] is not None
    assert "Portfolio Heat" in res_full["warning"]


def test_liquidity_oi_5pct_cap_and_max_contracts_cap():
    # Budget allows 10 spreads ($200 cost each), but thinnest leg OI = 60 => 5% = 3 contracts
    res = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=100000.0,
        open_risk_used=0.0,
        spread_mid=1.94,
        min_leg_oi=60,
        risk_per_trade_pct=2.0,
    )
    assert res["liquidity_cap"] == 3
    assert res["contracts"] == 3

    # Very high OI + tiny spread cost still capped by max_contracts_cap
    res_cap = compute_recommended_contracts(
        total_equity=500000.0,
        available_cash=500000.0,
        open_risk_used=0.0,
        spread_mid=1.00,
        min_leg_oi=50000,
        max_contracts_cap=25,
    )
    assert res_cap["contracts"] == 25


def test_slightly_over_budget_1_25x_fallback_vs_too_expensive():
    # Spread costs ~$2,207 (<= 1.25 * $2,000 = $2,500) => recommends 1 contract with warning
    res_slight = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=100000.0,
        open_risk_used=0.0,
        spread_mid=22.00,
        min_leg_oi=1000,
    )
    assert res_slight["contracts"] == 1
    assert res_slight["warning"] is not None
    assert "1 组" in res_slight["warning"]

    # Spread costs ~$3,007 (> 1.25 * $2,000) => returns 0 suggesting narrower width
    res_too_big = compute_recommended_contracts(
        total_equity=100000.0,
        available_cash=100000.0,
        open_risk_used=0.0,
        spread_mid=30.00,
        min_leg_oi=1000,
    )
    assert res_too_big["contracts"] == 0
    assert res_too_big["warning"] is not None
    assert "Width" in res_too_big["warning"]


def test_account_summary_calculations():
    summary = compute_account_summary(
        starting_capital=100000.0,
        open_executed_positions=[
            {"total_cost_basis": 1800.0, "unrealized_pnl": 450.0},
            {"total_cost_basis": 2200.0, "unrealized_pnl": -150.0},
        ],
        closed_executed_positions=[
            {"realized_pnl": 1200.0},
            {"realized_pnl": -400.0},
        ],
        max_open_risk_pct=20.0,
    )
    assert summary["realized_pnl_cum"] == 800.0
    assert summary["unrealized_pnl"] == 300.0
    assert summary["total_equity"] == 101100.0
    assert summary["available_cash"] == 96800.0  # 100000 + 800 - 4000
    assert summary["open_risk_used"] == 4000.0
    assert summary["open_risk_pct"] == pytest.approx(3.96, abs=0.01)
