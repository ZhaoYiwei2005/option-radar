"""$100,000 simulated equity ledger, Portfolio Heat tracking, and auto contract sizing."""

from __future__ import annotations

from typing import Any


def compute_account_summary(
    *,
    starting_capital: float,
    open_executed_positions: list[dict[str, Any]],
    closed_executed_positions: list[dict[str, Any]],
    max_open_risk_pct: float = 20.0,
) -> dict[str, Any]:
    """Compute live account equity, cash, unrealized/realized PnL, and Portfolio Heat."""
    used_cost_basis = sum(float(p.get("total_cost_basis") or 0.0) for p in open_executed_positions)
    realized_pnl_cum = sum(float(p.get("realized_pnl") or 0.0) for p in closed_executed_positions)
    unrealized_pnl_sum = sum(float(p.get("unrealized_pnl") or 0.0) for p in open_executed_positions)

    available_cash = starting_capital + realized_pnl_cum - used_cost_basis
    total_equity = starting_capital + realized_pnl_cum + unrealized_pnl_sum
    open_market_value = used_cost_basis + unrealized_pnl_sum
    open_risk_used = used_cost_basis  # For Debit Spreads, max loss == total cost basis
    max_open_risk_dollars = max(0.0, total_equity * (max_open_risk_pct / 100.0))
    open_risk_pct = (open_risk_used / total_equity * 100.0) if total_equity > 0 else 0.0
    total_return_pct = (
        ((total_equity - starting_capital) / starting_capital) * 100.0
        if starting_capital > 0
        else 0.0
    )

    return {
        "starting_capital": round(starting_capital, 2),
        "total_equity": round(total_equity, 2),
        "available_cash": round(available_cash, 2),
        "open_market_value": round(open_market_value, 2),
        "realized_pnl_cum": round(realized_pnl_cum, 2),
        "unrealized_pnl": round(unrealized_pnl_sum, 2),
        "total_pnl": round(realized_pnl_cum + unrealized_pnl_sum, 2),
        "total_return_pct": round(total_return_pct, 2),
        "open_risk_used": round(open_risk_used, 2),
        "open_risk_pct": round(open_risk_pct, 2),
        "max_open_risk_pct": round(max_open_risk_pct, 2),
        "max_open_risk_dollars": round(max_open_risk_dollars, 2),
        "remaining_heat": round(max(0.0, max_open_risk_dollars - open_risk_used), 2),
        "open_positions_count": len(open_executed_positions),
        "closed_positions_count": len(closed_executed_positions),
    }


def compute_recommended_contracts(
    total_equity: float,
    available_cash: float,
    open_risk_used: float,
    spread_mid: float,
    min_leg_oi: int,
    risk_per_trade_pct: float = 2.0,
    max_open_risk_pct: float = 20.0,
    slippage_per_leg: float = 0.03,
    fee_per_leg: float = 0.52,
    max_contracts_cap: int = 25,
) -> dict[str, Any]:
    """Auto-calculate recommended Debit Spread contracts respecting risk budget, heat, cash, and OI."""
    # Effective entry cost per spread including conservative 2-leg slippage and regulatory/broker fees
    effective_entry = spread_mid + 2.0 * slippage_per_leg
    cost_per_spread = effective_entry * 100.0 + 2.0 * fee_per_leg

    # 1. Single-trade risk budget (e.g. $100,000 * 2% = $2,000)
    risk_budget = max(0.0, total_equity * (risk_per_trade_pct / 100.0))

    # 2. Remaining portfolio heat (total open max loss <= max_open_risk_pct of equity)
    remaining_heat = max(0.0, total_equity * (max_open_risk_pct / 100.0) - open_risk_used)

    # 3. Binding capital constraint
    effective_budget = min(risk_budget, remaining_heat, max(0.0, available_cash))

    # 4. Liquidity cap: <= 5% of thinnest leg OI, capped at max_contracts_cap
    if min_leg_oi > 0:
        liquidity_cap = max(1, min(max_contracts_cap, int(min_leg_oi * 0.05)))
    else:
        liquidity_cap = max_contracts_cap

    raw_contracts = int(effective_budget // cost_per_spread) if cost_per_spread > 0 else 0
    contracts = min(raw_contracts, liquidity_cap)

    warning = None
    if contracts == 0:
        if remaining_heat < cost_per_spread:
            warning = "组合总风险已达上限（Portfolio Heat），建议先平仓再开新单"
        elif available_cash < cost_per_spread:
            warning = "模拟可用现金不足"
        elif cost_per_spread <= risk_budget * 1.25:
            contracts = 1
            warning = "单组成本略高于单笔 2% 预算，已按最小 1 组估算"
        else:
            warning = "单组成本超过单笔风险预算过多，建议缩小宽度 Width"

    total_risk = contracts * cost_per_spread
    return {
        "contracts": contracts,
        "effective_entry": round(effective_entry, 4),
        "risk_budget": round(risk_budget, 2),
        "remaining_heat": round(remaining_heat, 2),
        "liquidity_cap": liquidity_cap,
        "cost_per_spread": round(cost_per_spread, 2),
        "total_risk": round(total_risk, 2),
        "risk_pct_of_equity": round((total_risk / total_equity) * 100.0, 2)
        if total_equity > 0
        else 0.0,
        "warning": warning,
    }
