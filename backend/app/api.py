"""REST API router for Options Radar (Bearer token protected under /api/*)."""

from __future__ import annotations

import csv
import io
import secrets
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import APP_VERSION
from app.db import Database, utc_now_iso
from app.engine.market_calendar import get_market_status
from app.engine.scanner import run_scan
from app.engine.sizer import compute_account_summary
from app.engine.tracker import (
    close_position_manually,
    compute_analytics,
    record_equity_snapshot,
    refresh_positions,
)
from app.models import (
    ClosePositionRequest,
    ExecuteCandidateRequest,
    MockStepRequest,
    ScanRunRequest,
    SettingsUpdateRequest,
    SkipCandidateRequest,
    UpdatePositionRulesRequest,
)
from app.providers.base import MarketDataProvider
from app.providers.mock_provider import MockMarketDataProvider

bearer_scheme = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_active_provider(
    request: Request, provider_override: Optional[str] = None
) -> MarketDataProvider:
    db: Database = request.app.state.db
    name = (provider_override or db.get_settings().get("data_provider") or "yfinance").lower()
    if name == "mock":
        return request.app.state.mock_provider
    return request.app.state.yf_provider


def require_bearer_auth(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> None:
    expected_token: str = request.app.state.config.api_token
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not secrets.compare_digest(credentials.credentials, expected_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


public_router = APIRouter()
api_router = APIRouter(prefix="/api", dependencies=[Depends(require_bearer_auth)])


@public_router.get("/health")
def health(request: Request) -> dict[str, Any]:
    db: Database = request.app.state.db
    settings = db.get_settings()
    provider_name = settings.get("data_provider", "yfinance")
    market = get_market_status()
    return {
        "status": "ok",
        "service": "options-radar",
        "version": APP_VERSION,
        "provider": provider_name,
        "scheduler_enabled": bool(settings.get("scheduler_enabled", True)),
        "market": market,
    }


@api_router.get("/dashboard")
def get_dashboard(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    settings = db.get_settings()
    exec_open = db.list_positions(status="OPEN", is_shadow=0)
    exec_closed = db.list_positions(status="CLOSED", is_shadow=0)
    shadow_open = db.list_positions(status="OPEN", is_shadow=1)

    account = compute_account_summary(
        starting_capital=float(settings.get("starting_capital", 100000.0)),
        open_executed_positions=exec_open,
        closed_executed_positions=exec_closed,
        max_open_risk_pct=float(settings.get("max_open_risk_pct", 20.0)),
    )
    analytics = compute_analytics(db)
    provider_name = settings.get("data_provider", "yfinance")
    mock_provider: MockMarketDataProvider = request.app.state.mock_provider

    return {
        "account": account,
        "performance": analytics["executed"],
        "shadow_summary": {
            "open_count": len(shadow_open),
            "closed_count": analytics["shadow"]["closed_count"],
            "net_pnl": analytics["shadow"]["net_pnl"],
            "win_rate": analytics["shadow"]["win_rate"],
        },
        "unread_notifications": db.count_unread_notifications(),
        "market": get_market_status(),
        "latest_scan_run": db.get_latest_scan_run(),
        "provider": provider_name,
        "mock_state": mock_provider.get_state_summary() if provider_name == "mock" else None,
        "risk_per_trade_pct": float(settings.get("risk_per_trade_pct", 2.0)),
    }


def _annotate_candidates_with_guard(
    db: Database, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for c in candidates:
        item = dict(c)
        guard = None
        if item.get("decision") == "PENDING":
            guard = db.check_execute_guard(
                symbol=item["symbol"],
                direction=item["direction"],
                market_date_et=item["market_date_et"],
            )
        item["execute_blocked_code"] = guard["code"] if guard else None
        item["execute_blocked_badge"] = guard["badge"] if guard else None
        item["execute_blocked_reason"] = guard["reason"] if guard else None
        enriched.append(item)
    return enriched


@api_router.post("/scan/run")
def trigger_scan(
    request: Request,
    payload: Optional[ScanRunRequest] = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    override = payload.provider if payload else None
    provider = get_active_provider(request, override)
    result = run_scan(db, provider, trigger_type="MANUAL")
    result["candidates"] = _annotate_candidates_with_guard(db, result.get("candidates") or [])
    return result


@api_router.get("/candidates")
def list_candidates(
    date_str: Optional[str] = Query(default=None, alias="date"),
    direction: str = Query(default="ALL"),
    decision: str = Query(default="ALL"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _annotate_candidates_with_guard(
        db,
        db.list_candidates(
            market_date_et=date_str,
            direction=direction.upper(),
            decision=decision.upper(),
            limit=limit,
        ),
    )
    latest_run = db.get_latest_scan_run()
    return {
        "latest_scan_run": latest_run,
        "count": len(items),
        "candidates": items,
    }


def _open_position_from_candidate(
    *,
    db: Database,
    provider: MarketDataProvider,
    candidate: dict[str, Any],
    is_shadow: bool,
    mode: str,
    contracts: int,
    actual_entry_price: Optional[float],
    stock_stop_price: Optional[float],
    option_stop_pct: Optional[float],
    tp_max_profit_pct: Optional[float],
    max_hold_trading_days: Optional[int],
    min_dte_exit: Optional[int],
    notes: Optional[str],
) -> dict[str, Any]:
    settings = db.get_settings()
    slippage = float(settings.get("slippage_per_leg", 0.03))
    fee = float(settings.get("fee_per_leg", 0.52))
    width = float(candidate["width"])

    if actual_entry_price is not None:
        entry_debit = round(float(actual_entry_price), 4)
    else:
        entry_debit = round(float(candidate["spread_mid"]) + 2.0 * slippage, 4)

    if entry_debit <= 0 or entry_debit >= width:
        raise HTTPException(
            status_code=400,
            detail=f"成交净价 (${entry_debit:.2f}) 必须大于 0 且小于价差宽度 (${width:.2f})",
        )

    entry_fees = round(2.0 * fee * contracts, 2)
    est_exit_fees = round(2.0 * fee * contracts, 2)
    total_cost_basis = round(entry_debit * 100.0 * contracts + entry_fees, 2)
    max_profit_total = round(
        max(0.0, width * 100.0 * contracts - est_exit_fees - total_cost_basis), 2
    )

    today = provider.get_current_market_date()
    exp_date = date.fromisoformat(candidate["expiration"])
    remaining_dte = (exp_date - today).days

    # Initial unrealized PnL reflects round-trip friction right at entry
    init_mid = float(candidate["spread_mid"])
    init_cons = float(candidate.get("spread_bid") or init_mid)
    est_exit_now = max(0.0, init_mid - 2.0 * slippage)
    init_unrealized = round(
        est_exit_now * 100.0 * contracts - est_exit_fees - total_cost_basis, 2
    )
    init_unrealized_pct = (
        round((init_unrealized / total_cost_basis) * 100.0, 2)
        if total_cost_basis > 0
        else 0.0
    )

    now_iso = utc_now_iso()
    position = db.insert_position(
        {
            "candidate_id": candidate["id"],
            "is_shadow": 1 if is_shadow else 0,
            "mode": mode,
            "symbol": candidate["symbol"],
            "direction": candidate["direction"],
            "strategy": candidate["strategy"],
            "expiration": candidate["expiration"],
            "long_strike": candidate["long_strike"],
            "short_strike": candidate["short_strike"],
            "width": width,
            "contracts": contracts,
            "entry_time_utc": now_iso,
            "entry_date_et": candidate["market_date_et"],
            "entry_spot": candidate["spot_price"],
            "entry_debit": entry_debit,
            "entry_fees": entry_fees,
            "total_cost_basis": total_cost_basis,
            "max_profit_total": max_profit_total,
            "stock_stop_price": (
                round(float(stock_stop_price), 2)
                if stock_stop_price is not None
                else float(candidate["invalidation_price"])
            ),
            "option_stop_pct": (
                float(option_stop_pct)
                if option_stop_pct is not None
                else float(settings.get("option_stop_pct", 40.0))
            ),
            "tp_max_profit_pct": (
                float(tp_max_profit_pct)
                if tp_max_profit_pct is not None
                else float(settings.get("tp_max_profit_pct", 35.0))
            ),
            "max_hold_trading_days": (
                int(max_hold_trading_days)
                if max_hold_trading_days is not None
                else int(settings.get("max_hold_trading_days", 10))
            ),
            "min_dte_exit": (
                int(min_dte_exit)
                if min_dte_exit is not None
                else int(settings.get("min_dte_exit", 14))
            ),
            "status": "OPEN",
            "last_updated_utc": now_iso,
            "current_spot": candidate["spot_price"],
            "current_spread_mid": init_mid,
            "current_spread_conservative": init_cons,
            "remaining_dte": remaining_dte,
            "trading_days_held": 0,
            "unrealized_pnl": init_unrealized,
            "unrealized_pct": init_unrealized_pct,
            "is_quote_stale": 0,
            "notes": notes,
        }
    )
    return position


@api_router.post("/candidates/{candidate_id}/execute")
def execute_candidate(
    candidate_id: int,
    request: Request,
    payload: Optional[ExecuteCandidateRequest] = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    cand = db.get_candidate(candidate_id)
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if cand["decision"] in {"EXECUTED", "SKIPPED"}:
        raise HTTPException(
            status_code=409,
            detail=f"该候选已处理（当前状态：{cand['decision']}）",
        )

    guard = db.check_execute_guard(
        symbol=cand["symbol"],
        direction=cand["direction"],
        market_date_et=cand["market_date_et"],
    )
    if guard:
        raise HTTPException(status_code=409, detail=guard["reason"])

    req = payload or ExecuteCandidateRequest()
    contracts = req.contracts if req.contracts is not None else int(cand["recommended_contracts"])
    if contracts <= 0:
        raise HTTPException(
            status_code=400,
            detail="推荐组数为 0（可能触发组合风控上限或现金不足），如需强制开仓请手动指定组数",
        )

    provider = get_active_provider(request)
    position = _open_position_from_candidate(
        db=db,
        provider=provider,
        candidate=cand,
        is_shadow=False,
        mode=req.mode,
        contracts=contracts,
        actual_entry_price=req.actual_entry_price,
        stock_stop_price=req.stock_stop_price,
        option_stop_pct=req.option_stop_pct,
        tp_max_profit_pct=req.tp_max_profit_pct,
        max_hold_trading_days=req.max_hold_trading_days,
        min_dte_exit=req.min_dte_exit,
        notes=req.notes,
    )
    updated_cand = db.update_candidate_decision(candidate_id, "EXECUTED")
    record_equity_snapshot(db, cand["market_date_et"])

    # Warn if portfolio heat crossed threshold after execution
    settings = db.get_settings()
    account = compute_account_summary(
        starting_capital=float(settings.get("starting_capital", 100000.0)),
        open_executed_positions=db.list_positions(status="OPEN", is_shadow=0),
        closed_executed_positions=db.list_positions(status="CLOSED", is_shadow=0),
        max_open_risk_pct=float(settings.get("max_open_risk_pct", 20.0)),
    )
    if account["open_risk_pct"] >= account["max_open_risk_pct"]:
        db.create_notification(
            level="WARNING",
            category="RISK",
            title=f"组合风控警戒：已用敞口 {account['open_risk_pct']:.1f}%",
            message=(
                f"当前活跃仓位最大亏损总和 ${account['open_risk_used']:,.2f}，"
                f"已达到/超过 Portfolio Heat 上限 {account['max_open_risk_pct']:.0f}%。"
            ),
            related_id=position["id"],
        )

    return {
        "candidate": updated_cand,
        "position": position,
        "account": account,
    }


@api_router.post("/candidates/{candidate_id}/skip")
def skip_candidate(
    candidate_id: int,
    request: Request,
    payload: Optional[SkipCandidateRequest] = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    cand = db.get_candidate(candidate_id)
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if cand["decision"] in {"EXECUTED", "SKIPPED"}:
        raise HTTPException(
            status_code=409,
            detail=f"该候选已处理（当前状态：{cand['decision']}）",
        )

    guard = db.check_execute_guard(
        symbol=cand["symbol"],
        direction=cand["direction"],
        market_date_et=cand["market_date_et"],
    )
    if guard:
        raise HTTPException(status_code=409, detail=guard["reason"])

    req = payload or SkipCandidateRequest()
    provider = get_active_provider(request)
    shadow_contracts = max(1, int(cand["recommended_contracts"] or 1))
    position = _open_position_from_candidate(
        db=db,
        provider=provider,
        candidate=cand,
        is_shadow=True,
        mode="PAPER",
        contracts=shadow_contracts,
        actual_entry_price=None,
        stock_stop_price=None,
        option_stop_pct=None,
        tp_max_profit_pct=None,
        max_hold_trading_days=None,
        min_dte_exit=None,
        notes=req.notes,
    )
    updated_cand = db.update_candidate_decision(candidate_id, "SKIPPED")
    return {
        "candidate": updated_cand,
        "position": position,
    }


@api_router.get("/positions")
def list_positions(
    status_filter: str = Query(default="OPEN", alias="status"),
    shadow: Optional[int] = Query(default=None),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = db.list_positions(status=status_filter.upper(), is_shadow=shadow)
    return {
        "count": len(items),
        "positions": items,
    }


@api_router.post("/positions/refresh")
def trigger_positions_refresh(
    request: Request,
    provider: Optional[str] = Query(default=None),
    eod_check: bool = Query(default=False),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    active_provider = get_active_provider(request, provider)
    return refresh_positions(
        db, active_provider, record_snapshot=False, force_eod_check=eod_check
    )


@api_router.post("/positions/{position_id}/close")
def manual_close_position(
    position_id: int,
    request: Request,
    payload: Optional[ClosePositionRequest] = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    req = payload or ClosePositionRequest()
    provider = get_active_provider(request)
    closed = close_position_manually(
        db,
        provider,
        position_id,
        actual_exit_price=req.actual_exit_price,
        notes=req.notes,
    )
    if not closed:
        raise HTTPException(
            status_code=404,
            detail="Open position not found or already closed",
        )
    return {"position": closed}


@api_router.patch("/positions/{position_id}/rules")
def patch_position_rules(
    position_id: int,
    payload: UpdatePositionRulesRequest,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    existing = db.get_position(position_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Position not found")
    updated = db.update_position_rules(position_id, payload.model_dump(exclude_none=True))
    return {"position": updated}


@api_router.post("/mock/step")
def mock_step(
    request: Request,
    payload: MockStepRequest,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    settings = db.get_settings()
    if settings.get("data_provider") != "mock":
        raise HTTPException(
            status_code=400,
            detail="行情推演接口仅在 mock 数据源模式下可用，请先在设置中切换至 mock 模式",
        )
    mock_provider: MockMarketDataProvider = request.app.state.mock_provider

    if payload.action == "advance_day":
        state = mock_provider.advance_days(payload.days)
    elif payload.action == "shock":
        if not payload.symbol or payload.pct_change is None:
            raise HTTPException(
                status_code=400,
                detail="shock 操作必须提供 symbol 与 pct_change",
            )
        state = mock_provider.apply_shock(payload.symbol, payload.pct_change)
    elif payload.action == "empty_scan_mode":
        state = mock_provider.set_empty_scan_mode(bool(payload.empty_scan))
    elif payload.action == "reset":
        state = mock_provider.reset()
    elif payload.action == "eod_close":
        state = mock_provider.get_state_summary()
    else:
        raise HTTPException(status_code=400, detail="Unsupported mock action")

    refresh_result = None
    if payload.action == "eod_close":
        refresh_result = refresh_positions(
            db, mock_provider, record_snapshot=True, force_eod_check=True
        )
    elif payload.auto_refresh and payload.action in {"advance_day", "shock"}:
        refresh_result = refresh_positions(db, mock_provider, record_snapshot=True)

    return {
        "mock_state": state,
        "refresh": refresh_result,
    }


@api_router.get("/analytics")
def get_analytics(db: Database = Depends(get_db)) -> dict[str, Any]:
    return compute_analytics(db)


@api_router.get("/analytics/export.csv")
def export_analytics_csv(db: Database = Depends(get_db)) -> StreamingResponse:
    closed = db.list_positions(status="CLOSED")
    output = io.StringIO()
    # UTF-8 BOM so Excel displays Chinese notes/headers properly
    output.write("\ufeff")
    fieldnames = [
        "id",
        "pool",
        "mode",
        "symbol",
        "direction",
        "strategy",
        "expiration",
        "long_strike",
        "short_strike",
        "width",
        "contracts",
        "entry_date_et",
        "entry_spot",
        "entry_debit",
        "entry_fees",
        "total_cost_basis",
        "exit_date_et",
        "exit_spot",
        "exit_price",
        "exit_fees",
        "exit_reason",
        "trading_days_held",
        "remaining_dte",
        "realized_pnl",
        "realized_pct",
        "notes",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for pos in closed:
        row = {k: pos.get(k) for k in fieldnames if k != "pool"}
        row["pool"] = "SHADOW" if int(pos.get("is_shadow") or 0) == 1 else "EXECUTED"
        writer.writerow(row)

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="options_radar_trades.csv"'},
    )


@api_router.get("/notifications")
def list_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    unread_only: bool = Query(default=False),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = db.list_notifications(limit=limit, unread_only=unread_only)
    return {
        "unread_count": db.count_unread_notifications(),
        "notifications": items,
    }


@api_router.post("/notifications/read-all")
def read_all_notifications(db: Database = Depends(get_db)) -> dict[str, Any]:
    updated = db.mark_all_notifications_read()
    return {"marked_read": updated, "unread_count": 0}


@api_router.post("/notifications/{notification_id}/read")
def read_single_notification(
    notification_id: int, db: Database = Depends(get_db)
) -> dict[str, Any]:
    db.mark_notification_read(notification_id)
    return {"unread_count": db.count_unread_notifications()}


@api_router.get("/settings")
def get_settings(db: Database = Depends(get_db)) -> dict[str, Any]:
    return {"settings": db.get_settings()}


@api_router.put("/settings")
def put_settings(
    request: Request,
    payload: SettingsUpdateRequest,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    apply_open = bool(payload.apply_to_open_positions)
    patch = payload.model_dump(exclude_none=True, exclude={"apply_to_open_positions"})
    current = db.get_settings()
    merged = {**current, **patch}
    if int(merged["dte_min"]) >= int(merged["dte_max"]):
        raise HTTPException(status_code=400, detail="dte_min 必须小于 dte_max")
    if float(merged["min_debit_pct_of_width"]) >= float(merged["max_debit_pct_of_width"]):
        raise HTTPException(
            status_code=400, detail="min_debit_pct_of_width 必须小于 max_debit_pct_of_width"
        )
    updated = db.update_settings(patch)

    synced_count = 0
    refresh_result = None
    if apply_open:
        synced_count = db.sync_open_positions_rules(
            {
                "option_stop_pct": updated.get("option_stop_pct"),
                "tp_max_profit_pct": updated.get("tp_max_profit_pct"),
                "max_hold_trading_days": updated.get("max_hold_trading_days"),
                "min_dte_exit": updated.get("min_dte_exit"),
            }
        )
        if synced_count > 0:
            provider = get_active_provider(request)
            refresh_result = refresh_positions(db, provider, record_snapshot=False)

    return {
        "settings": updated,
        "synced_open_positions": synced_count,
        "refresh": refresh_result,
    }
