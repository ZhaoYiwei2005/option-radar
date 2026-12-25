"""Unit tests for auto tracker, all 5 exit triggers, stale-quote guard, and shadow isolation."""

from __future__ import annotations

from datetime import date, timedelta

from app.db import Database, utc_now_iso
from app.engine.sizer import compute_account_summary
from app.engine.tracker import evaluate_exit_reason, refresh_positions
from app.providers.mock_provider import MockMarketDataProvider


def _seed_position(
    db: Database,
    *,
    symbol: str,
    direction: str,
    expiration: str,
    long_strike: float,
    short_strike: float,
    entry_date: str,
    entry_spot: float,
    entry_debit: float,
    stock_stop_price: float,
    contracts: int = 2,
    is_shadow: int = 0,
    option_stop_pct: float = 40.0,
    tp_max_profit_pct: float = 60.0,
    max_hold_trading_days: int = 10,
    min_dte_exit: int = 14,
) -> dict:
    width = abs(long_strike - short_strike)
    entry_fees = round(2.0 * 0.52 * contracts, 2)
    total_cost = round(entry_debit * 100.0 * contracts + entry_fees, 2)
    max_profit = round(max(0.0, width * 100.0 * contracts - entry_fees - total_cost), 2)
    return db.insert_position(
        {
            "candidate_id": None,
            "is_shadow": is_shadow,
            "mode": "PAPER",
            "symbol": symbol,
            "direction": direction,
            "strategy": "PUT_DEBIT_SPREAD" if direction == "BEARISH" else "CALL_DEBIT_SPREAD",
            "expiration": expiration,
            "long_strike": long_strike,
            "short_strike": short_strike,
            "width": width,
            "contracts": contracts,
            "entry_time_utc": utc_now_iso(),
            "entry_date_et": entry_date,
            "entry_spot": entry_spot,
            "entry_debit": entry_debit,
            "entry_fees": entry_fees,
            "total_cost_basis": total_cost,
            "max_profit_total": max_profit,
            "stock_stop_price": stock_stop_price,
            "option_stop_pct": option_stop_pct,
            "tp_max_profit_pct": tp_max_profit_pct,
            "max_hold_trading_days": max_hold_trading_days,
            "min_dte_exit": min_dte_exit,
            "status": "OPEN",
            "last_updated_utc": utc_now_iso(),
            "current_spot": entry_spot,
            "current_spread_mid": entry_debit,
            "current_spread_conservative": entry_debit,
            "remaining_dte": 35,
            "trading_days_held": 0,
            "unrealized_pnl": 0.0,
            "unrealized_pct": 0.0,
            "is_quote_stale": 0,
            "notes": None,
        }
    )


def test_exit_priority_all_five_rules():
    # 1. STOCK_STOP Bearish & Bullish
    assert (
        evaluate_exit_reason(
            direction="BEARISH",
            spot=142.0,
            stock_stop_price=141.5,
            unrealized_pnl=-100.0,
            unrealized_pct=-10.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=60.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=2,
            max_hold_trading_days=10,
        )
        == "STOCK_STOP"
    )
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=140.0,
            stock_stop_price=142.0,
            unrealized_pnl=-100.0,
            unrealized_pct=-10.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=60.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=2,
            max_hold_trading_days=10,
        )
        == "STOCK_STOP"
    )
    # 2. OPTION_STOP (-40%)
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=145.0,
            stock_stop_price=140.0,
            unrealized_pnl=-850.0,
            unrealized_pct=-42.5,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=60.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=2,
            max_hold_trading_days=10,
        )
        == "OPTION_STOP"
    )
    # 3. TAKE_PROFIT (+35% ROI on cost basis)
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=160.0,
            stock_stop_price=140.0,
            unrealized_pnl=720.0,
            unrealized_pct=36.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=28,
            min_dte_exit=14,
            trading_days_held=3,
            max_hold_trading_days=10,
        )
        == "TAKE_PROFIT"
    )
    # Below ROI threshold should NOT trigger take profit yet
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=152.0,
            stock_stop_price=140.0,
            unrealized_pnl=620.0,
            unrealized_pct=31.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=28,
            min_dte_exit=14,
            trading_days_held=3,
            max_hold_trading_days=10,
        )
        is None
    )
    # 4. DTE_STOP (<= 14)
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=148.0,
            stock_stop_price=140.0,
            unrealized_pnl=100.0,
            unrealized_pct=5.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=60.0,
            remaining_dte=14,
            min_dte_exit=14,
            trading_days_held=5,
            max_hold_trading_days=10,
        )
        == "DTE_STOP"
    )
    # 5. TIME_STOP (>= 10 trading days)
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=148.0,
            stock_stop_price=140.0,
            unrealized_pnl=100.0,
            unrealized_pct=5.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=60.0,
            remaining_dte=22,
            min_dte_exit=14,
            trading_days_held=10,
            max_hold_trading_days=10,
        )
        == "TIME_STOP"
    )


def test_tracker_triggers_take_profit_and_stock_stop_end_to_end():
    start = date(2026, 6, 1)
    exp = (start + timedelta(days=39)).isoformat()
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=start)

    # Bearish ANT spread: entry spot 138.20, stop at 141.00
    p_bear = _seed_position(
        db,
        symbol="ANT",
        direction="BEARISH",
        expiration=exp,
        long_strike=140.0,
        short_strike=125.0,
        entry_date=start.isoformat(),
        entry_spot=138.20,
        entry_debit=5.50,
        stock_stop_price=141.00,
    )
    # Bullish NVDA spread: entry spot 146.50, stop at 143.50
    p_bull = _seed_position(
        db,
        symbol="NVDA",
        direction="BULLISH",
        expiration=exp,
        long_strike=145.0,
        short_strike=160.0,
        entry_date=start.isoformat(),
        entry_spot=146.50,
        entry_debit=5.80,
        stock_stop_price=143.50,
    )

    # Shock ANT down -22% => deep ITM Put Debit Spread => TAKE_PROFIT
    provider.apply_shock("ANT", -22.0)
    # Shock NVDA down -5% => breaches stock stop 143.50 => STOCK_STOP
    provider.apply_shock("NVDA", -5.0)

    res = refresh_positions(db, provider)
    assert res["closed_count"] == 2

    bear_after = db.get_position(p_bear["id"])
    bull_after = db.get_position(p_bull["id"])
    assert bear_after["status"] == "CLOSED"
    assert bear_after["exit_reason"] == "TAKE_PROFIT"
    assert bear_after["realized_pnl"] > 0

    assert bull_after["status"] == "CLOSED"
    assert bull_after["exit_reason"] == "STOCK_STOP"
    assert bull_after["realized_pnl"] < 0

    # Notifications emitted for both executed closures
    notifs = db.list_notifications(limit=10)
    levels = {n["level"] for n in notifs}
    assert levels == {"PROFIT", "STOP"}
    db.close()


def test_tracker_time_stop_and_dte_stop():
    start = date(2026, 6, 1)
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=start)

    # Position A: far expiration (50 DTE) -> should hit TIME_STOP after 10 trading days
    p_time = _seed_position(
        db,
        symbol="NVDA",
        direction="BULLISH",
        expiration=(start + timedelta(days=50)).isoformat(),
        long_strike=145.0,
        short_strike=160.0,
        entry_date=start.isoformat(),
        entry_spot=146.50,
        entry_debit=6.00,
        stock_stop_price=120.0,  # wide stop so stock stop doesn't interfere
        option_stop_pct=85.0,
    )
    # Position B: shorter expiration (20 DTE) -> after 6 calendar days (4 trading days) hits DTE_STOP (<=14)
    p_dte = _seed_position(
        db,
        symbol="META",
        direction="BULLISH",
        expiration=(start + timedelta(days=20)).isoformat(),
        long_strike=625.0,
        short_strike=640.0,
        entry_date=start.isoformat(),
        entry_spot=628.00,
        entry_debit=5.50,
        stock_stop_price=550.0,
        option_stop_pct=85.0,
    )

    # Advance 5 trading days (7 calendar days) => META DTE drops to 13 <= 14
    provider.advance_days(5)
    refresh_positions(db, provider)
    assert db.get_position(p_dte["id"])["status"] == "CLOSED"
    assert db.get_position(p_dte["id"])["exit_reason"] == "DTE_STOP"
    assert db.get_position(p_time["id"])["status"] == "OPEN"

    # Advance another 5 trading days (total 10 trading days) => NVDA hits TIME_STOP
    provider.advance_days(5)
    refresh_positions(db, provider)
    assert db.get_position(p_time["id"])["status"] == "CLOSED"
    assert db.get_position(p_time["id"])["exit_reason"] == "TIME_STOP"
    db.close()


def test_dirty_quote_protection_prevents_false_stop_loss():
    start = date(2026, 6, 1)
    exp = (start + timedelta(days=39)).isoformat()
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=start)

    pos = _seed_position(
        db,
        symbol="ANT",
        direction="BEARISH",
        expiration=exp,
        long_strike=140.0,
        short_strike=125.0,
        entry_date=start.isoformat(),
        entry_spot=138.20,
        entry_debit=5.50,
        stock_stop_price=141.00,
    )

    # Corrupt option chain quotes (missing bid/ask)
    provider.set_corrupt_quotes("ANT", True)
    res = refresh_positions(db, provider)
    assert res["stale_count"] == 1
    assert res["closed_count"] == 0

    after = db.get_position(pos["id"])
    assert after["status"] == "OPEN"
    assert after["is_quote_stale"] == 1
    assert after["current_spread_mid"] == 5.50  # kept last valid mark
    db.close()


def test_shadow_pool_does_not_pollute_executed_ledger_or_notifications():
    start = date(2026, 6, 1)
    exp = (start + timedelta(days=39)).isoformat()
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=start)

    shadow_pos = _seed_position(
        db,
        symbol="ANT",
        direction="BEARISH",
        expiration=exp,
        long_strike=140.0,
        short_strike=125.0,
        entry_date=start.isoformat(),
        entry_spot=138.20,
        entry_debit=5.50,
        stock_stop_price=141.00,
        is_shadow=1,
    )

    # Trigger stock stop on shadow position
    provider.apply_shock("ANT", 6.0)
    res = refresh_positions(db, provider)
    assert res["closed_count"] == 1

    after = db.get_position(shadow_pos["id"])
    assert after["status"] == "CLOSED"
    assert after["exit_reason"] == "STOCK_STOP"
    assert after["is_shadow"] == 1

    # Executed account ledger remains completely untouched at $100,000!
    acct = compute_account_summary(
        starting_capital=100000.0,
        open_executed_positions=db.list_positions(status="OPEN", is_shadow=0),
        closed_executed_positions=db.list_positions(status="CLOSED", is_shadow=0),
    )
    assert acct["total_equity"] == 100000.0
    assert acct["available_cash"] == 100000.0
    assert acct["realized_pnl_cum"] == 0.0

    # Shadow exits must not spam user executed AUTO_EXIT notifications
    assert db.list_notifications(limit=10) == []
    db.close()


def test_eod_close_modes_weak_only_vs_all_and_half_days():
    from app.engine.market_calendar import is_nyse_early_close_day

    assert is_nyse_early_close_day(date(2026, 12, 24)) is True   # Christmas Eve
    assert is_nyse_early_close_day(date(2026, 11, 27)) is True   # Black Friday
    assert is_nyse_early_close_day(date(2026, 12, 28)) is False  # Regular Monday

    # WEAK_ONLY: keep >= +10% winner overnight, cut < +10% weak/losing position at 15:50 ET
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=148.0,
            stock_stop_price=140.0,
            unrealized_pnl=300.0,
            unrealized_pct=15.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=0,
            max_hold_trading_days=10,
            is_eod_window=True,
            eod_close_mode="WEAK_ONLY",
            eod_keep_winner_min_roi_pct=10.0,
        )
        is None
    )
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=146.0,
            stock_stop_price=140.0,
            unrealized_pnl=80.0,
            unrealized_pct=4.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=0,
            max_hold_trading_days=10,
            is_eod_window=True,
            eod_close_mode="WEAK_ONLY",
            eod_keep_winner_min_roi_pct=10.0,
        )
        == "EOD_CLOSE"
    )
    # ALL: forcibly closes even a +20% winner at 15:50 ET
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=150.0,
            stock_stop_price=140.0,
            unrealized_pnl=400.0,
            unrealized_pct=20.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=0,
            max_hold_trading_days=10,
            is_eod_window=True,
            eod_close_mode="ALL",
            eod_keep_winner_min_roi_pct=10.0,
        )
        == "EOD_CLOSE"
    )
    # Outside EOD window, WEAK_ONLY / ALL does not trigger
    assert (
        evaluate_exit_reason(
            direction="BULLISH",
            spot=146.0,
            stock_stop_price=140.0,
            unrealized_pnl=-100.0,
            unrealized_pct=-5.0,
            option_stop_pct=40.0,
            max_profit_total=2000.0,
            tp_max_profit_pct=35.0,
            remaining_dte=30,
            min_dte_exit=14,
            trading_days_held=0,
            max_hold_trading_days=10,
            is_eod_window=False,
            eod_close_mode="ALL",
            eod_keep_winner_min_roi_pct=10.0,
        )
        is None
    )

