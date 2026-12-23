"""Multi-direction opening candidate scanner and vertical Debit Spread builder."""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any, Optional

from app.db import Database, utc_now_iso
from app.engine.market_calendar import is_third_friday
from app.engine.sizer import compute_account_summary, compute_recommended_contracts
from app.providers.base import MarketDataProvider, OptionContract, StockQuote

logger = logging.getLogger(__name__)


def _leg_spread_pct(leg: OptionContract) -> float:
    if not leg.is_valid_quote or leg.bid is None or leg.ask is None or not leg.mid or leg.mid <= 0:
        return 999.0
    return ((leg.ask - leg.bid) / leg.mid) * 100.0


def _is_five_dollar_strike(strike: float) -> bool:
    return abs(strike % 5.0) < 1e-6 or abs((strike % 5.0) - 5.0) < 1e-6


def _preferred_widths(spot: float) -> list[float]:
    if spot >= 100.0:
        return [15.0, 10.0, 20.0, 5.0]
    if spot >= 40.0:
        return [10.0, 5.0, 15.0]
    return [5.0, 2.5, 10.0]


def _select_expiration(
    expirations: list[str], today: date, dte_min: int, dte_max: int
) -> list[tuple[str, int, bool]]:
    """Filter expirations inside [dte_min, dte_max], prioritizing 3rd-Friday monthly options."""
    valid: list[tuple[str, int, bool]] = []
    for exp_str in expirations:
        try:
            exp_date = date.fromisoformat(exp_str)
        except ValueError:
            continue
        dte = (exp_date - today).days
        if dte_min <= dte <= dte_max:
            valid.append((exp_str, dte, is_third_friday(exp_date)))
    # Monthly 3rd Friday first, then closest to ideal 35 DTE
    valid.sort(key=lambda item: (0 if item[2] else 1, abs(item[1] - 35)))
    return valid


def _find_best_spread(
    *,
    provider: MarketDataProvider,
    quote: StockQuote,
    direction: str,
    today: date,
    settings: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Construct the highest-quality Call or Put Debit Spread passing all liquidity & R:R gates."""
    dte_min = int(settings.get("dte_min", 28))
    dte_max = int(settings.get("dte_max", 45))
    min_leg_oi = int(settings.get("min_leg_oi", 300))
    max_leg_spread_pct = float(settings.get("max_leg_spread_pct", 15.0))
    min_debit_pct = float(settings.get("min_debit_pct_of_width", 25.0))
    max_debit_pct = float(settings.get("max_debit_pct_of_width", 46.0))
    slippage = float(settings.get("slippage_per_leg", 0.03))
    fee = float(settings.get("fee_per_leg", 0.52))

    expirations = provider.get_expirations(quote.symbol)
    ranked_exps = _select_expiration(expirations, today, dte_min, dte_max)
    if not ranked_exps:
        return None

    option_type = "put" if direction == "BEARISH" else "call"
    widths = _preferred_widths(quote.spot)

    best: Optional[dict[str, Any]] = None
    best_rank_key: Optional[tuple[Any, ...]] = None

    # Inspect up to top 3 candidate expirations (monthly first)
    for exp_str, dte, is_monthly in ranked_exps[:3]:
        chain = provider.get_option_chain(quote.symbol, exp_str)
        if not chain:
            continue
        contracts = chain.puts if option_type == "put" else chain.calls
        by_strike = {round(c.strike, 4): c for c in contracts}

        for width_idx, width in enumerate(widths):
            # Look for long strikes near spot
            for long_leg in contracts:
                if not long_leg.is_valid_quote or not long_leg.mid or long_leg.mid <= 0:
                    continue
                if long_leg.open_interest < min_leg_oi:
                    continue
                long_sp = _leg_spread_pct(long_leg)
                if long_sp > max_leg_spread_pct:
                    continue

                # Anchor long leg near spot:
                # Bearish Put Debit: Buy near/slightly above spot (0.94*spot to 1.08*spot)
                # Bullish Call Debit: Buy near/slightly below spot (0.92*spot to 1.06*spot)
                if direction == "BEARISH":
                    if not (quote.spot * 0.92 <= long_leg.strike <= quote.spot * 1.08):
                        continue
                    target_short = round(long_leg.strike - width, 4)
                else:
                    if not (quote.spot * 0.92 <= long_leg.strike <= quote.spot * 1.08):
                        continue
                    target_short = round(long_leg.strike + width, 4)

                short_leg = by_strike.get(target_short)
                if not short_leg or not short_leg.is_valid_quote or not short_leg.mid or short_leg.mid <= 0:
                    continue
                if short_leg.open_interest < min_leg_oi:
                    continue
                short_sp = _leg_spread_pct(short_leg)
                if short_sp > max_leg_spread_pct:
                    continue

                spread_mid = round(long_leg.mid - short_leg.mid, 4)
                if spread_mid <= 0 or spread_mid >= width:
                    continue

                debit_pct = (spread_mid / width) * 100.0
                if not (min_debit_pct <= debit_pct <= max_debit_pct):
                    continue

                spread_bid = round(max(0.0, (long_leg.bid or 0.0) - (short_leg.ask or 0.0)), 4)
                spread_ask = round(max(0.0, (long_leg.ask or 0.0) - (short_leg.bid or 0.0)), 4)

                eff_entry = spread_mid + 2.0 * slippage
                if eff_entry >= width:
                    continue
                per_spread_max_loss = round(eff_entry * 100.0 + 2.0 * fee, 2)
                per_spread_max_profit = round((width - eff_entry) * 100.0 - 4.0 * fee, 2)
                if per_spread_max_profit <= 0 or per_spread_max_loss <= 0:
                    continue

                rr_ratio = round(per_spread_max_profit / per_spread_max_loss, 2)
                if direction == "BEARISH":
                    breakeven = round(long_leg.strike - eff_entry, 2)
                    # Prefer buying strike near/slightly above spot
                    strike_dist = abs((long_leg.strike - quote.spot) / max(quote.spot, 1.0))
                else:
                    breakeven = round(long_leg.strike + eff_entry, 2)
                    strike_dist = abs((long_leg.strike - quote.spot) / max(quote.spot, 1.0))

                both_five = _is_five_dollar_strike(long_leg.strike) and _is_five_dollar_strike(
                    short_leg.strike
                )
                avg_spread_pct = (long_sp + short_sp) / 2.0
                min_oi = min(long_leg.open_interest, short_leg.open_interest)

                # Lower rank tuple is better:
                # Prefer monthly exp -> $5 strikes -> default width -> close to ATM -> ideal debit (~36%) -> tight spread
                rank_key = (
                    0 if is_monthly else 1,
                    0 if (both_five or quote.spot < 50.0) else 1,
                    width_idx,
                    round(strike_dist, 3),
                    round(abs(debit_pct - 36.0), 2),
                    round(avg_spread_pct, 2),
                )
                if best_rank_key is None or rank_key < best_rank_key:
                    best_rank_key = rank_key
                    best = {
                        "expiration": exp_str,
                        "dte": dte,
                        "is_monthly": is_monthly,
                        "long_leg": long_leg,
                        "short_leg": short_leg,
                        "width": width,
                        "spread_mid": round(spread_mid, 2),
                        "spread_bid": round(spread_bid, 2),
                        "spread_ask": round(spread_ask, 2),
                        "debit_pct_of_width": round(debit_pct, 2),
                        "per_spread_max_loss": per_spread_max_loss,
                        "per_spread_max_profit": per_spread_max_profit,
                        "rr_ratio": rr_ratio,
                        "breakeven": breakeven,
                        "min_oi": min_oi,
                        "avg_spread_pct": round(avg_spread_pct, 2),
                    }
        if best is not None:
            break

    return best


def _score_candidate(
    *,
    abs_rs_pct: float,
    rvol: float,
    debit_pct: float,
    min_oi: int,
    avg_spread_pct: float,
) -> float:
    """Weighted 0-100 score: |RS| 40%, RVOL 25%, Debit/Width 20%, Liquidity (OI & spread) 15%."""
    rs_score = min(1.0, abs_rs_pct / 6.0) * 40.0
    rvol_score = min(1.0, max(0.0, rvol - 1.0) / 2.5) * 25.0
    debit_score = min(1.0, max(0.0, (46.0 - debit_pct) / 21.0)) * 20.0
    oi_part = min(1.0, min_oi / 3000.0) * 7.5
    spread_part = min(1.0, max(0.0, (15.0 - avg_spread_pct) / 15.0)) * 7.5
    return round(rs_score + rvol_score + debit_score + oi_part + spread_part, 1)


def run_scan(
    db: Database,
    provider: MarketDataProvider,
    *,
    trigger_type: str = "MANUAL",
) -> dict[str, Any]:
    """Run a full multi-direction scan, build Debit Spreads, auto-size contracts, and notify."""
    settings = db.get_settings()
    today = provider.get_current_market_date()
    market_date_et = today.isoformat()
    run_time = utc_now_iso()

    watchlist: list[str] = list(settings.get("watchlist") or [])
    min_rs = float(settings.get("min_rs_vs_qqq_pct", 2.0))
    min_rvol = float(settings.get("min_rvol", 1.3))
    max_candidates = int(settings.get("max_candidates_per_scan", 6))
    earnings_filter = bool(settings.get("earnings_filter_enabled", True))
    earnings_blackout = int(settings.get("earnings_blackout_days", 7))
    stock_stop_buf = float(settings.get("stock_stop_buffer_pct", 0.5)) / 100.0

    scan_run_id = db.create_scan_run(
        run_time_utc=run_time,
        market_date_et=market_date_et,
        provider=provider.name,
        trigger_type=trigger_type,
        universe_size=len(watchlist),
        status="RUNNING",
    )

    qqq = provider.get_stock_quote("QQQ")
    spy = provider.get_stock_quote("SPY")
    if qqq is None:
        note = "无法获取基准 QQQ 行情，本次扫描中止"
        db.update_scan_run(
            scan_run_id,
            status="FAILED",
            note=note,
        )
        db.create_notification(
            level="WARNING",
            category="SCAN",
            title="扫描失败：缺少 QQQ 基准行情",
            message=note,
            related_id=scan_run_id,
        )
        return {
            "scan_run": db.get_latest_scan_run(),
            "candidates": [],
            "skipped_notes": [note],
        }

    # Compute current account state for live auto-sizing
    account = compute_account_summary(
        starting_capital=float(settings.get("starting_capital", 100000.0)),
        open_executed_positions=db.list_positions(status="OPEN", is_shadow=0),
        closed_executed_positions=db.list_positions(status="CLOSED", is_shadow=0),
        max_open_risk_pct=float(settings.get("max_open_risk_pct", 20.0)),
    )

    # Expire previous PENDING candidates from same market date so fresh scan is authoritative
    db.expire_pending_candidates_for_date(market_date_et)

    scored_items: list[dict[str, Any]] = []
    skipped_notes: list[str] = []
    failed_symbols = 0

    for raw_sym in watchlist:
        sym = str(raw_sym).strip().upper()
        if not sym or sym in {"QQQ", "SPY"}:
            continue
        try:
            quote = provider.get_stock_quote(sym)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Quote fetch failed for %s: %s", sym, exc)
            failed_symbols += 1
            continue

        if quote is None:
            failed_symbols += 1
            continue

        # 1. Multi-direction relative strength + VWAP + RVOL filter (checked first to avoid extra earnings API calls)
        rs_vs_qqq = round(quote.day_chg_pct - qqq.day_chg_pct, 2)
        direction: Optional[str] = None
        strategy: Optional[str] = None

        if rs_vs_qqq <= -min_rs and quote.spot < quote.vwap and quote.rvol >= min_rvol:
            direction = "BEARISH"
            strategy = "PUT_DEBIT_SPREAD"
        elif rs_vs_qqq >= min_rs and quote.spot > quote.vwap and quote.rvol >= min_rvol:
            direction = "BULLISH"
            strategy = "CALL_DEBIT_SPREAD"

        if not direction or not strategy:
            continue

        # 2. Earnings blackout filter (lazy lookup only for momentum-qualifying symbols)
        earnings_date = quote.earnings_date or provider.get_earnings_date(sym)
        if earnings_filter and earnings_date:
            try:
                e_date = date.fromisoformat(earnings_date)
                days_to_earnings = (e_date - today).days
                if 0 <= days_to_earnings <= earnings_blackout:
                    skipped_notes.append(
                        f"{sym}: 财报窗口剔除（{earnings_date}，仅剩 {days_to_earnings} 天）"
                    )
                    continue
            except ValueError:
                pass

        # 3. Spread builder & liquidity / R:R gate
        spread = _find_best_spread(
            provider=provider,
            quote=quote,
            direction=direction,
            today=today,
            settings=settings,
        )
        if not spread:
            skipped_notes.append(f"{sym} ({direction}): 未找到满足流动性/赔率门禁的 Debit Spread")
            continue

        score = _score_candidate(
            abs_rs_pct=abs(rs_vs_qqq),
            rvol=quote.rvol,
            debit_pct=spread["debit_pct_of_width"],
            min_oi=spread["min_oi"],
            avg_spread_pct=spread["avg_spread_pct"],
        )

        # 4. Invalidation price (Stock Stop)
        if direction == "BEARISH":
            invalidation_price = round(max(quote.day_high, quote.vwap) * (1.0 + stock_stop_buf), 2)
        else:
            invalidation_price = round(min(quote.day_low, quote.vwap) * (1.0 - stock_stop_buf), 2)

        # 5. Auto-sizing against live $100k account equity & Portfolio Heat
        sizing = compute_recommended_contracts(
            total_equity=account["total_equity"],
            available_cash=account["available_cash"],
            open_risk_used=account["open_risk_used"],
            spread_mid=spread["spread_mid"],
            min_leg_oi=spread["min_oi"],
            risk_per_trade_pct=float(settings.get("risk_per_trade_pct", 2.0)),
            max_open_risk_pct=float(settings.get("max_open_risk_pct", 20.0)),
            slippage_per_leg=float(settings.get("slippage_per_leg", 0.03)),
            fee_per_leg=float(settings.get("fee_per_leg", 0.52)),
            max_contracts_cap=int(settings.get("max_contracts_cap", 25)),
        )

        dir_label = "明显弱于 QQQ 且压制在 VWAP 下方" if direction == "BEARISH" else "明显强于 QQQ 且站稳 VWAP 上方"
        rationale = [
            f"相对强弱 RS vs QQQ: {rs_vs_qqq:+.2f}%（{dir_label}）",
            f"相对成交量 RVOL: {quote.rvol:.2f}x（放量确认）",
            f"价差性价比: Mid ${spread['spread_mid']:.2f} / Width ${spread['width']:.0f} = {spread['debit_pct_of_width']:.1f}%（理论盈亏比 {spread['rr_ratio']:.2f}:1）",
            f"流动性达标: 最小 OI {spread['min_oi']}，平均点差 {spread['avg_spread_pct']:.1f}%{'（标准月权）' if spread['is_monthly'] else ''}",
            f"财报安全: {('下次财报 ' + earnings_date) if earnings_date else '近期无财报风险'}",
        ]

        long_leg: OptionContract = spread["long_leg"]
        short_leg: OptionContract = spread["short_leg"]

        scored_items.append(
            {
                "scan_run_id": scan_run_id,
                "market_date_et": market_date_et,
                "symbol": sym,
                "direction": direction,
                "strategy": strategy,
                "score": score,
                "spot_price": round(quote.spot, 2),
                "day_chg_pct": round(quote.day_chg_pct, 2),
                "rs_vs_qqq_pct": rs_vs_qqq,
                "rvol": round(quote.rvol, 2),
                "vwap": round(quote.vwap, 2),
                "day_high": round(quote.day_high, 2),
                "day_low": round(quote.day_low, 2),
                "earnings_date": earnings_date,
                "rationale_json": json.dumps(rationale, ensure_ascii=False),
                "expiration": spread["expiration"],
                "dte": spread["dte"],
                "long_strike": long_leg.strike,
                "short_strike": short_leg.strike,
                "width": spread["width"],
                "long_bid": long_leg.bid,
                "long_ask": long_leg.ask,
                "long_mid": long_leg.mid,
                "long_iv": long_leg.implied_volatility,
                "long_oi": long_leg.open_interest,
                "short_bid": short_leg.bid,
                "short_ask": short_leg.ask,
                "short_mid": short_leg.mid,
                "short_iv": short_leg.implied_volatility,
                "short_oi": short_leg.open_interest,
                "spread_mid": spread["spread_mid"],
                "spread_bid": spread["spread_bid"],
                "spread_ask": spread["spread_ask"],
                "debit_pct_of_width": spread["debit_pct_of_width"],
                "recommended_contracts": sizing["contracts"],
                "per_spread_max_loss": spread["per_spread_max_loss"],
                "per_spread_max_profit": spread["per_spread_max_profit"],
                "rr_ratio": spread["rr_ratio"],
                "breakeven": spread["breakeven"],
                "invalidation_price": invalidation_price,
                "sizing_warning": sizing["warning"],
                "decision": "PENDING",
                "decided_at": None,
                "created_at": utc_now_iso(),
            }
        )

    scored_items.sort(key=lambda item: item["score"], reverse=True)
    selected = scored_items[:max_candidates]
    persisted = [db.insert_candidate(item) for item in selected]

    status = "PARTIAL" if failed_symbols > 0 else "SUCCESS"
    if not persisted:
        note = "今日空仓 — 标的池内无同时满足 RS、RVOL、VWAP 与价差性价比的高质量机会"
    else:
        bull_cnt = sum(1 for c in persisted if c["direction"] == "BULLISH")
        bear_cnt = sum(1 for c in persisted if c["direction"] == "BEARISH")
        syms_str = ", ".join(c["symbol"] for c in persisted)
        note = f"发现 {len(persisted)} 个候选（做多 {bull_cnt} / 做空 {bear_cnt}）：{syms_str}"

    db.update_scan_run(
        scan_run_id,
        qqq_price=round(qqq.spot, 2),
        qqq_chg_pct=round(qqq.day_chg_pct, 2),
        spy_price=round(spy.spot, 2) if spy else None,
        spy_chg_pct=round(spy.day_chg_pct, 2) if spy else None,
        candidates_found=len(persisted),
        status=status,
        note=note,
    )

    if not persisted:
        db.create_notification(
            level="INFO",
            category="SCAN",
            title="今日空仓：无高胜率候选",
            message=f"[{market_date_et}] 扫描 {len(watchlist)} 只标的（QQQ {qqq.day_chg_pct:+.2f}%），未出现满足全部纪律门禁的机会，建议保持现金观望。",
            related_id=scan_run_id,
        )
    else:
        bull_cnt = sum(1 for c in persisted if c["direction"] == "BULLISH")
        bear_cnt = sum(1 for c in persisted if c["direction"] == "BEARISH")
        top_names = ", ".join(
            f"{c['symbol']}({'多' if c['direction'] == 'BULLISH' else '空'})" for c in persisted
        )
        db.create_notification(
            level="SIGNAL",
            category="SCAN",
            title=f"新开盘信号：{len(persisted)} 只候选（多 {bull_cnt} / 空 {bear_cnt}）",
            message=f"[{market_date_et}] QQQ {qqq.day_chg_pct:+.2f}% | 候选：{top_names}。请审核并决策 Execute 或 Skip。",
            related_id=scan_run_id,
        )

    return {
        "scan_run": db.get_latest_scan_run(),
        "candidates": persisted,
        "skipped_notes": skipped_notes,
    }
