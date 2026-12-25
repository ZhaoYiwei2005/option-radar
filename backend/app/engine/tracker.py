"""Auto tracker, 5-level exit engine (executed + shadow pools), and performance analytics."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date
from typing import Any, Optional

from app.db import Database, utc_now_iso
from app.engine.market_calendar import count_trading_days_between, is_in_eod_close_window
from app.engine.sizer import compute_account_summary
from app.providers.base import MarketDataProvider

logger = logging.getLogger(__name__)

EXIT_REASON_LABELS: dict[str, str] = {
    "STOCK_STOP": "正股失效止损",
    "OPTION_STOP": "期权硬止损",
    "TAKE_PROFIT": "自动止盈 (ROI)",
    "DTE_STOP": "临期保护止损 (DTE)",
    "TIME_STOP": "时间止损 (持仓周期到期)",
    "EOD_CLOSE": "尾盘防过夜平仓",
    "MANUAL": "人工手动平仓",
}


def record_equity_snapshot(db: Database, market_date_et: str) -> dict[str, Any]:
    """Persist a point-in-time equity snapshot for the executed portfolio."""
    settings = db.get_settings()
    summary = compute_account_summary(
        starting_capital=float(settings.get("starting_capital", 100000.0)),
        open_executed_positions=db.list_positions(status="OPEN", is_shadow=0),
        closed_executed_positions=db.list_positions(status="CLOSED", is_shadow=0),
        max_open_risk_pct=float(settings.get("max_open_risk_pct", 20.0)),
    )
    db.insert_equity_snapshot(
        snapshot_time_utc=utc_now_iso(),
        market_date_et=market_date_et,
        cash=summary["available_cash"],
        open_market_value=summary["open_market_value"],
        total_equity=summary["total_equity"],
        realized_pnl_cum=summary["realized_pnl_cum"],
        unrealized_pnl=summary["unrealized_pnl"],
        open_risk_used=summary["open_risk_used"],
    )
    return summary


def evaluate_exit_reason(
    *,
    direction: str,
    spot: float,
    stock_stop_price: float,
    unrealized_pnl: float,
    unrealized_pct: float,
    option_stop_pct: float,
    max_profit_total: float,
    tp_max_profit_pct: float,
    remaining_dte: int,
    min_dte_exit: int,
    trading_days_held: int,
    max_hold_trading_days: int,
    is_eod_window: bool = False,
    eod_close_mode: str = "OFF",
    eod_keep_winner_min_roi_pct: float = 10.0,
) -> Optional[str]:
    """Evaluate automatic exit rules in strict priority order (including 15:50 ET EOD overnight cut)."""
    # 1. STOCK_STOP (primary invalidation stop)
    if direction == "BEARISH" and spot >= stock_stop_price:
        return "STOCK_STOP"
    if direction == "BULLISH" and spot <= stock_stop_price:
        return "STOCK_STOP"

    # 2. OPTION_STOP (hard option drawdown backstop, default -40%)
    if unrealized_pct <= -abs(option_stop_pct):
        return "OPTION_STOP"

    # 3. TAKE_PROFIT (ROI % on cost basis, e.g. +35% return on total_cost_basis)
    if tp_max_profit_pct > 0 and unrealized_pct >= abs(tp_max_profit_pct):
        return "TAKE_PROFIT"

    # 4. DTE_STOP (avoid final 14-day gamma/theta cliff)
    if remaining_dte <= min_dte_exit:
        return "DTE_STOP"

    # 5. TIME_STOP (recycle capital after 10 trading days)
    if trading_days_held >= max_hold_trading_days:
        return "TIME_STOP"

    # 6. EOD_CLOSE (15:50 ET overnight risk control)
    mode = (eod_close_mode or "OFF").upper()
    if is_eod_window and mode != "OFF":
        if mode == "ALL":
            return "EOD_CLOSE"
        if mode == "WEAK_ONLY" and unrealized_pct < float(eod_keep_winner_min_roi_pct):
            return "EOD_CLOSE"

    return None


def refresh_positions(
    db: Database,
    provider: MarketDataProvider,
    *,
    record_snapshot: bool = False,
    force_eod_check: bool = False,
) -> dict[str, Any]:
    """Mark all OPEN positions (executed + shadow) to market and enforce exit rules."""
    settings = db.get_settings()
    slippage = float(settings.get("slippage_per_leg", 0.03))
    fee = float(settings.get("fee_per_leg", 0.52))
    eod_close_mode = str(settings.get("eod_close_mode", "WEAK_ONLY")).upper()
    eod_keep_winner_min_roi_pct = float(settings.get("eod_keep_winner_min_roi_pct", 10.0))
    is_eod_window = bool(force_eod_check) or (
        provider.name != "mock" and is_in_eod_close_window()
    )
    today = provider.get_current_market_date()
    today_iso = today.isoformat()
    now_iso = utc_now_iso()

    open_positions = db.list_positions(status="OPEN")
    updated_count = 0
    stale_count = 0
    closed_events: list[dict[str, Any]] = []

    for pos in open_positions:
        pid = int(pos["id"])
        symbol = str(pos["symbol"])
        direction = str(pos["direction"])
        option_type = "put" if direction == "BEARISH" else "call"
        contracts = int(pos["contracts"])
        total_cost_basis = float(pos["total_cost_basis"])
        max_profit_total = float(pos["max_profit_total"])

        exp_date = date.fromisoformat(pos["expiration"])
        entry_date = date.fromisoformat(pos["entry_date_et"])
        remaining_dte = (exp_date - today).days
        trading_days_held = count_trading_days_between(entry_date, today)

        quote = provider.get_stock_quote(symbol)
        spread_legs = provider.get_spread_quotes(
            symbol,
            option_type,
            pos["expiration"],
            float(pos["long_strike"]),
            float(pos["short_strike"]),
        )

        # Dirty / stale quote protection: NEVER misfire stop-loss on missing Yahoo bid/ask!
        legs_valid = (
            quote is not None
            and spread_legs is not None
            and spread_legs[0].is_valid_quote
            and spread_legs[1].is_valid_quote
            and spread_legs[0].mid is not None
            and spread_legs[1].mid is not None
        )

        if not legs_valid:
            stale_count += 1
            last_spot = (
                quote.spot
                if quote is not None
                else float(pos.get("current_spot") or pos["entry_spot"])
            )
            last_mid = float(pos.get("current_spread_mid") or pos["entry_debit"])
            last_cons = float(pos.get("current_spread_conservative") or last_mid)
            db.update_position_mark(
                pid,
                last_updated_utc=now_iso,
                current_spot=round(last_spot, 2),
                current_spread_mid=round(last_mid, 4),
                current_spread_conservative=round(last_cons, 4),
                remaining_dte=remaining_dte,
                trading_days_held=trading_days_held,
                unrealized_pnl=float(pos.get("unrealized_pnl") or 0.0),
                unrealized_pct=float(pos.get("unrealized_pct") or 0.0),
                is_quote_stale=1,
            )
            updated_count += 1
            continue

        assert quote is not None and spread_legs is not None
        long_leg, short_leg = spread_legs
        assert long_leg.mid is not None and short_leg.mid is not None

        mid_val = round(max(0.0, long_leg.mid - short_leg.mid), 4)
        conservative_val = round(
            max(0.0, (long_leg.bid or 0.0) - (short_leg.ask or 0.0)), 4
        )
        est_exit_price = round(max(0.0, mid_val - 2.0 * slippage), 4)
        est_exit_fees = round(2.0 * fee * contracts, 2)
        unrealized_pnl = round(
            est_exit_price * 100.0 * contracts - est_exit_fees - total_cost_basis, 2
        )
        unrealized_pct = (
            round((unrealized_pnl / total_cost_basis) * 100.0, 2)
            if total_cost_basis > 0
            else 0.0
        )

        exit_reason = evaluate_exit_reason(
            direction=direction,
            spot=quote.spot,
            stock_stop_price=float(pos["stock_stop_price"]),
            unrealized_pnl=unrealized_pnl,
            unrealized_pct=unrealized_pct,
            option_stop_pct=float(pos["option_stop_pct"]),
            max_profit_total=max_profit_total,
            tp_max_profit_pct=float(pos["tp_max_profit_pct"]),
            remaining_dte=remaining_dte,
            min_dte_exit=int(pos["min_dte_exit"]),
            trading_days_held=trading_days_held,
            max_hold_trading_days=int(pos["max_hold_trading_days"]),
            is_eod_window=is_eod_window,
            eod_close_mode=eod_close_mode,
            eod_keep_winner_min_roi_pct=eod_keep_winner_min_roi_pct,
        )

        if exit_reason:
            closed = db.close_position(
                pid,
                exit_time_utc=now_iso,
                exit_date_et=today_iso,
                exit_spot=round(quote.spot, 2),
                exit_price=est_exit_price,
                exit_fees=est_exit_fees,
                exit_reason=exit_reason,
                realized_pnl=unrealized_pnl,
                realized_pct=unrealized_pct,
                remaining_dte=remaining_dte,
                trading_days_held=trading_days_held,
                current_spread_mid=mid_val,
                current_spread_conservative=conservative_val,
            )
            if closed:
                closed_events.append(closed)
                # Push prominent in-app notification for user's executed pool (is_shadow == 0)
                if int(pos["is_shadow"]) == 0:
                    if exit_reason == "TAKE_PROFIT":
                        level = "PROFIT"
                    elif exit_reason == "EOD_CLOSE" and unrealized_pnl >= 0:
                        level = "INFO"
                    else:
                        level = "STOP"
                    reason_cn = EXIT_REASON_LABELS.get(exit_reason, exit_reason)
                    spread_desc = (
                        f"{symbol} {pos['expiration']} "
                        f"${pos['long_strike']:g}/${pos['short_strike']:g} "
                        f"{'Put' if direction == 'BEARISH' else 'Call'} Spread x{contracts}"
                    )
                    db.create_notification(
                        level=level,
                        category="AUTO_EXIT",
                        title=f"自动平仓 [{reason_cn}] — {symbol} ({unrealized_pnl:+,.2f} / {unrealized_pct:+.1f}%)",
                        message=(
                            f"{spread_desc} 已触发 {reason_cn}。"
                            f"正股现价 ${quote.spot:.2f}（止损位 ${float(pos['stock_stop_price']):.2f}），"
                            f"平仓估值 ${est_exit_price:.2f}，净盈亏 ${unrealized_pnl:+,.2f}（{unrealized_pct:+.1f}%）。"
                        ),
                        related_id=pid,
                    )
        else:
            db.update_position_mark(
                pid,
                last_updated_utc=now_iso,
                current_spot=round(quote.spot, 2),
                current_spread_mid=mid_val,
                current_spread_conservative=conservative_val,
                remaining_dte=remaining_dte,
                trading_days_held=trading_days_held,
                unrealized_pnl=unrealized_pnl,
                unrealized_pct=unrealized_pct,
                is_quote_stale=0,
            )
        updated_count += 1

    if record_snapshot or closed_events:
        record_equity_snapshot(db, today_iso)

    return {
        "market_date_et": today_iso,
        "checked_count": len(open_positions),
        "updated_count": updated_count,
        "stale_count": stale_count,
        "closed_count": len(closed_events),
        "closed_positions": closed_events,
    }


def close_position_manually(
    db: Database,
    provider: MarketDataProvider,
    position_id: int,
    *,
    actual_exit_price: Optional[float] = None,
    notes: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Close an open position manually with optional real fill price override."""
    pos = db.get_position(position_id)
    if not pos or pos["status"] != "OPEN":
        return None

    settings = db.get_settings()
    slippage = float(settings.get("slippage_per_leg", 0.03))
    fee = float(settings.get("fee_per_leg", 0.52))
    today = provider.get_current_market_date()
    today_iso = today.isoformat()
    now_iso = utc_now_iso()

    contracts = int(pos["contracts"])
    total_cost_basis = float(pos["total_cost_basis"])
    exp_date = date.fromisoformat(pos["expiration"])
    entry_date = date.fromisoformat(pos["entry_date_et"])
    remaining_dte = (exp_date - today).days
    trading_days_held = count_trading_days_between(entry_date, today)

    quote = provider.get_stock_quote(pos["symbol"])
    exit_spot = round(quote.spot, 2) if quote else float(pos.get("current_spot") or pos["entry_spot"])
    mid_val = float(pos.get("current_spread_mid") or pos["entry_debit"])
    cons_val = float(pos.get("current_spread_conservative") or mid_val)

    if actual_exit_price is not None:
        exit_price = round(max(0.0, float(actual_exit_price)), 4)
    else:
        exit_price = round(max(0.0, mid_val - 2.0 * slippage), 4)

    exit_fees = round(2.0 * fee * contracts, 2)
    realized_pnl = round(exit_price * 100.0 * contracts - exit_fees - total_cost_basis, 2)
    realized_pct = (
        round((realized_pnl / total_cost_basis) * 100.0, 2) if total_cost_basis > 0 else 0.0
    )

    closed = db.close_position(
        position_id,
        exit_time_utc=now_iso,
        exit_date_et=today_iso,
        exit_spot=exit_spot,
        exit_price=exit_price,
        exit_fees=exit_fees,
        exit_reason="MANUAL",
        realized_pnl=realized_pnl,
        realized_pct=realized_pct,
        remaining_dte=remaining_dte,
        trading_days_held=trading_days_held,
        current_spread_mid=mid_val,
        current_spread_conservative=cons_val,
        notes=notes,
    )
    if closed and int(pos["is_shadow"]) == 0:
        record_equity_snapshot(db, today_iso)
        db.create_notification(
            level="PROFIT" if realized_pnl >= 0 else "INFO",
            category="AUTO_EXIT",
            title=f"手动平仓 — {pos['symbol']} ({realized_pnl:+,.2f} / {realized_pct:+.1f}%)",
            message=f"{pos['symbol']} 已按 ${exit_price:.2f} 手动平仓，净盈亏 ${realized_pnl:+,.2f}（{realized_pct:+.1f}%）。",
            related_id=position_id,
        )
    return closed


def _calc_pool_stats(closed: list[dict[str, Any]], open_pos: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [float(p.get("realized_pnl") or 0.0) for p in closed]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    total_trades = len(pnls)
    win_rate = round((len(wins) / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
    avg_win = round(sum(wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(sum(losses) / len(losses), 2) if losses else 0.0
    payoff_ratio = round(abs(avg_win / avg_loss), 2) if avg_loss < 0 else (round(avg_win, 2) if avg_win > 0 else 0.0)
    expectancy = round(sum(pnls) / total_trades, 2) if total_trades > 0 else 0.0
    total_realized = round(sum(pnls), 2)
    total_unrealized = round(sum(float(p.get("unrealized_pnl") or 0.0) for p in open_pos), 2)
    avg_hold_days = (
        round(sum(int(p.get("trading_days_held") or 0) for p in closed) / total_trades, 1)
        if total_trades > 0
        else 0.0
    )
    return {
        "closed_count": total_trades,
        "open_count": len(open_pos),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff_ratio": payoff_ratio,
        "expectancy": expectancy,
        "total_realized_pnl": total_realized,
        "total_unrealized_pnl": total_unrealized,
        "net_pnl": round(total_realized + total_unrealized, 2),
        "avg_hold_days": avg_hold_days,
    }


def compute_analytics(db: Database) -> dict[str, Any]:
    """Compute dual equity curves (Executed vs All Signals) and full journal metrics."""
    settings = db.get_settings()
    starting_capital = float(settings.get("starting_capital", 100000.0))

    exec_open = db.list_positions(status="OPEN", is_shadow=0)
    exec_closed = db.list_positions(status="CLOSED", is_shadow=0)
    shadow_open = db.list_positions(status="OPEN", is_shadow=1)
    shadow_closed = db.list_positions(status="CLOSED", is_shadow=1)

    executed_stats = _calc_pool_stats(exec_closed, exec_open)
    shadow_stats = _calc_pool_stats(shadow_closed, shadow_open)
    all_stats = _calc_pool_stats(exec_closed + shadow_closed, exec_open + shadow_open)

    # Human filter Alpha: executed net PnL minus shadow net PnL (and per-trade expectancy delta)
    filter_alpha_dollars = round(
        executed_stats["net_pnl"] - shadow_stats["net_pnl"], 2
    )
    filter_expectancy_delta = round(
        executed_stats["expectancy"] - all_stats["expectancy"], 2
    )

    # Exit reason breakdown (executed pool)
    reason_counts = Counter(p.get("exit_reason") or "UNKNOWN" for p in exec_closed)
    exit_reason_breakdown = [
        {
            "reason": r,
            "label": EXIT_REASON_LABELS.get(r, r),
            "count": c,
        }
        for r, c in reason_counts.most_common()
    ]

    # Build dual equity curve over chronological trade close events + live mark-to-market endpoint
    all_closed_sorted = sorted(
        exec_closed + shadow_closed,
        key=lambda p: (p.get("exit_time_utc") or "", p["id"]),
    )

    curve_points: list[dict[str, Any]] = [
        {
            "label": "起始本金",
            "date": (
                all_closed_sorted[0].get("entry_date_et")
                if all_closed_sorted
                else (exec_open[0]["entry_date_et"] if exec_open else "Start")
            ),
            "executed_equity": round(starting_capital, 2),
            "all_signals_equity": round(starting_capital, 2),
        }
    ]
    exec_cum = 0.0
    all_cum = 0.0
    for idx, pos in enumerate(all_closed_sorted, start=1):
        pnl = float(pos.get("realized_pnl") or 0.0)
        all_cum += pnl
        if int(pos["is_shadow"]) == 0:
            exec_cum += pnl
        curve_points.append(
            {
                "label": f"#{idx} {pos['symbol']} ({'执行' if int(pos['is_shadow']) == 0 else '影子'})",
                "date": pos.get("exit_date_et") or "",
                "executed_equity": round(starting_capital + exec_cum, 2),
                "all_signals_equity": round(starting_capital + all_cum, 2),
            }
        )

    # Append live mark-to-market point if there are open positions
    if exec_open or shadow_open:
        curve_points.append(
            {
                "label": "当前实时净值",
                "date": "Now",
                "executed_equity": round(
                    starting_capital + exec_cum + executed_stats["total_unrealized_pnl"], 2
                ),
                "all_signals_equity": round(
                    starting_capital + all_cum + all_stats["total_unrealized_pnl"], 2
                ),
            }
        )

    return {
        "starting_capital": round(starting_capital, 2),
        "executed": executed_stats,
        "shadow": shadow_stats,
        "all_signals": all_stats,
        "human_filter_alpha": {
            "net_pnl_diff": filter_alpha_dollars,
            "expectancy_vs_all": filter_expectancy_delta,
            "verdict": (
                "人工筛选正在创造正 Alpha"
                if filter_expectancy_delta > 0
                else (
                    "人工筛选暂低于全量基准，建议复盘跳过单"
                    if filter_expectancy_delta < 0
                    else "样本积累中，暂无明显差异"
                )
            ),
        },
        "exit_reason_breakdown": exit_reason_breakdown,
        "equity_curve": curve_points,
        "equity_snapshots": db.list_equity_snapshots(limit=365),
        "closed_trades": sorted(
            exec_closed + shadow_closed,
            key=lambda p: (p.get("exit_time_utc") or "", p["id"]),
            reverse=True,
        ),
    }
