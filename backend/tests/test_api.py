"""End-to-end REST API integration tests: Auth, CORS, Scan -> Execute/Skip -> Mock Step -> Analytics/CSV."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import RuntimeConfig
from app.main import create_app


def _make_client() -> tuple[TestClient, dict[str, str]]:
    cfg = RuntimeConfig(
        api_token="test-secret-token-123",
        allowed_origins=["https://demo-user.github.io", "http://127.0.0.1:5173"],
        db_path=":memory:",
        default_provider="mock",
        enable_scheduler=False,
        log_level="WARNING",
    )
    app = create_app(config=cfg, enable_scheduler=False)
    headers = {"Authorization": "Bearer test-secret-token-123"}
    return TestClient(app), headers


def test_auth_enforcement_and_cors_headers():
    client, headers = _make_client()
    with client:
        # /health is unauthenticated
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        # Missing Bearer token -> 401
        r_no_auth = client.get("/api/dashboard")
        assert r_no_auth.status_code == 401

        # Wrong Bearer token -> 401
        r_bad_auth = client.get(
            "/api/dashboard", headers={"Authorization": "Bearer wrong-token"}
        )
        assert r_bad_auth.status_code == 401

        # CORS preflight from GitHub Pages origin succeeds
        r_cors = client.options(
            "/api/dashboard",
            headers={
                "Origin": "https://demo-user.github.io",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        assert r_cors.status_code == 200
        assert r_cors.headers.get("access-control-allow-origin") == "https://demo-user.github.io"

        # Valid token succeeds
        r_ok = client.get("/api/dashboard", headers=headers)
        assert r_ok.status_code == 200
        assert r_ok.json()["account"]["starting_capital"] == 100000.0


def test_full_closed_loop_scan_execute_skip_mock_step_analytics_csv():
    client, headers = _make_client()
    with client:
        # 1. Run mock scan
        r_scan = client.post("/api/scan/run", json={"provider": "mock"}, headers=headers)
        assert r_scan.status_code == 200
        scan_data = r_scan.json()
        candidates = scan_data["candidates"]
        assert len(candidates) >= 3

        bear_cand = next(c for c in candidates if c["symbol"] == "ANT")
        bull_cand = next(c for c in candidates if c["symbol"] == "NVDA")
        skip_cand = next(
            c for c in candidates if c["symbol"] not in {"ANT", "NVDA"}
        )

        # 2. Execute Bearish (ANT) using auto-calculated contracts
        r_exec1 = client.post(
            f"/api/candidates/{bear_cand['id']}/execute",
            json={"mode": "PAPER", "notes": "Auto sized ANT bear spread"},
            headers=headers,
        )
        assert r_exec1.status_code == 200
        pos_ant = r_exec1.json()["position"]
        assert pos_ant["is_shadow"] == 0
        assert pos_ant["contracts"] == bear_cand["recommended_contracts"]

        # Re-executing same candidate must fail with 409
        r_dup = client.post(
            f"/api/candidates/{bear_cand['id']}/execute",
            json={"mode": "PAPER"},
            headers=headers,
        )
        assert r_dup.status_code == 409

        # 3. Execute Bullish (NVDA) as LIVE_SYNC with Robinhood actual entry fill override
        r_exec2 = client.post(
            f"/api/candidates/{bull_cand['id']}/execute",
            json={
                "mode": "LIVE_SYNC",
                "contracts": 2,
                "actual_entry_price": round(bull_cand["spread_mid"] + 0.05, 2),
                "notes": "Filled on Robinhood",
            },
            headers=headers,
        )
        assert r_exec2.status_code == 200
        pos_nvda = r_exec2.json()["position"]
        assert pos_nvda["mode"] == "LIVE_SYNC"
        assert pos_nvda["contracts"] == 2

        # 4. Skip third candidate -> enters Shadow Pool without changing cash
        acct_before_skip = client.get("/api/dashboard", headers=headers).json()["account"]
        r_skip = client.post(
            f"/api/candidates/{skip_cand['id']}/skip",
            json={"notes": "Skip for shadow tracking"},
            headers=headers,
        )
        assert r_skip.status_code == 200
        assert r_skip.json()["position"]["is_shadow"] == 1
        acct_after_skip = client.get("/api/dashboard", headers=headers).json()["account"]
        assert acct_after_skip["available_cash"] == acct_before_skip["available_cash"]
        assert acct_after_skip["open_risk_used"] == acct_before_skip["open_risk_used"]

        # 5. Update rules on NVDA position via PATCH, and verify global sync_open_positions
        r_patch = client.patch(
            f"/api/positions/{pos_nvda['id']}/rules",
            json={"tp_max_profit_pct": 55.0},
            headers=headers,
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["position"]["tp_max_profit_pct"] == 55.0

        r_sync = client.put(
            "/api/settings",
            json={"tp_max_profit_pct": 35.0, "apply_to_open_positions": True},
            headers=headers,
        )
        assert r_sync.status_code == 200
        assert r_sync.json()["synced_open_positions"] == 3
        open_after_sync = client.get("/api/positions?status=OPEN&shadow=0", headers=headers).json()["positions"]
        assert all(p["tp_max_profit_pct"] == 35.0 for p in open_after_sync)

        # 6. Mock step: shock ANT -25% => TAKE_PROFIT, shock NVDA -8% => STOCK_STOP
        r_step1 = client.post(
            "/api/mock/step",
            json={"action": "shock", "symbol": "ANT", "pct_change": -25.0},
            headers=headers,
        )
        assert r_step1.status_code == 200
        closed_ids = [p["id"] for p in r_step1.json()["refresh"]["closed_positions"]]
        assert pos_ant["id"] in closed_ids

        r_step2 = client.post(
            "/api/mock/step",
            json={"action": "shock", "symbol": "NVDA", "pct_change": -8.0},
            headers=headers,
        )
        assert r_step2.status_code == 200
        closed_ids2 = [p["id"] for p in r_step2.json()["refresh"]["closed_positions"]]
        assert pos_nvda["id"] in closed_ids2

        # 7. Verify notifications center contains SIGNAL + PROFIT + STOP, then mark all read
        r_notif = client.get("/api/notifications", headers=headers)
        assert r_notif.status_code == 200
        notif_data = r_notif.json()
        assert notif_data["unread_count"] >= 3
        levels = {n["level"] for n in notif_data["notifications"]}
        assert {"SIGNAL", "PROFIT", "STOP"}.issubset(levels)

        r_read = client.post("/api/notifications/read-all", headers=headers)
        assert r_read.status_code == 200
        assert r_read.json()["unread_count"] == 0

        # 8. Close shadow position manually so both pools appear in Analytics & CSV
        shadow_open = client.get(
            "/api/positions?status=OPEN&shadow=1", headers=headers
        ).json()["positions"]
        assert len(shadow_open) == 1
        r_close_shadow = client.post(
            f"/api/positions/{shadow_open[0]['id']}/close",
            json={"notes": "Manual review close"},
            headers=headers,
        )
        assert r_close_shadow.status_code == 200

        # 9. Verify Analytics dual curve & pool comparison
        r_ana = client.get("/api/analytics", headers=headers)
        assert r_ana.status_code == 200
        ana = r_ana.json()
        assert ana["executed"]["closed_count"] == 2
        assert ana["shadow"]["closed_count"] == 1
        assert len(ana["equity_curve"]) >= 4
        assert len(ana["exit_reason_breakdown"]) >= 2

        # 10. Export CSV
        r_csv = client.get("/api/analytics/export.csv", headers=headers)
        assert r_csv.status_code == 200
        assert "text/csv" in r_csv.headers["content-type"]
        csv_text = r_csv.text
        assert "EXECUTED" in csv_text
        assert "SHADOW" in csv_text
        assert "ANT" in csv_text
        assert "NVDA" in csv_text


def test_duplicate_entry_guard_same_day_and_active_position():
    client, headers = _make_client()
    with client:
        # 1. Scan #1 and execute ANT (BEARISH) and skip PLTR (BULLISH -> shadow only)
        cands1 = client.post("/api/scan/run", json={"provider": "mock"}, headers=headers).json()["candidates"]
        ant1 = next(c for c in cands1 if c["symbol"] == "ANT")
        pltr1 = next(c for c in cands1 if c["symbol"] == "PLTR")
        assert ant1["execute_blocked_code"] is None

        r_exec = client.post(
            f"/api/candidates/{ant1['id']}/execute",
            json={"mode": "PAPER"},
            headers=headers,
        )
        assert r_exec.status_code == 200
        ant_pos_id = r_exec.json()["position"]["id"]

        # Skip PLTR into shadow pool -> must NOT block executing PLTR on a re-scan
        assert client.post(f"/api/candidates/{pltr1['id']}/skip", json={}, headers=headers).status_code == 200

        # 2. Re-scan on the SAME trading day -> ANT BEARISH must be flagged & blocked (409)
        cands2 = client.post("/api/scan/run", json={"provider": "mock"}, headers=headers).json()["candidates"]
        ant2 = next(c for c in cands2 if c["symbol"] == "ANT")
        pltr2 = next(c for c in cands2 if c["symbol"] == "PLTR")
        assert ant2["execute_blocked_code"] == "SAME_DAY_DIRECTION"
        assert ant2["execute_blocked_badge"] == "今日同向已开仓"
        assert pltr2["execute_blocked_code"] is None  # shadow does not block execute

        r_dup_same_day = client.post(
            f"/api/candidates/{ant2['id']}/execute",
            json={"mode": "PAPER"},
            headers=headers,
        )
        assert r_dup_same_day.status_code == 409

        # 3. Even if ANT is closed today, same-day re-entry in BEARISH direction stays blocked
        assert client.post(f"/api/positions/{ant_pos_id}/close", json={}, headers=headers).status_code == 200
        cands2_after_close = client.get("/api/candidates?decision=PENDING", headers=headers).json()["candidates"]
        ant2_closed = next(c for c in cands2_after_close if c["id"] == ant2["id"])
        assert ant2_closed["execute_blocked_code"] == "SAME_DAY_DIRECTION"
        assert (
            client.post(f"/api/candidates/{ant2['id']}/execute", json={"mode": "PAPER"}, headers=headers).status_code
            == 409
        )

        # 4. Execute NVDA today, advance to NEXT trading day while NVDA is still OPEN -> blocked by ACTIVE_POSITION
        nvda2 = next(c for c in cands2 if c["symbol"] == "NVDA")
        r_nvda = client.post(f"/api/candidates/{nvda2['id']}/execute", json={"mode": "PAPER"}, headers=headers)
        assert r_nvda.status_code == 200
        nvda_pos_id = r_nvda.json()["position"]["id"]

        client.post(
            "/api/mock/step",
            json={"action": "advance_day", "days": 1, "auto_refresh": False},
            headers=headers,
        )
        # Re-establish strong trend on next day so NVDA & ANT qualify again
        client.post(
            "/api/mock/step",
            json={"action": "shock", "symbol": "NVDA", "pct_change": 4.0, "auto_refresh": False},
            headers=headers,
        )
        client.post(
            "/api/mock/step",
            json={"action": "shock", "symbol": "ANT", "pct_change": -4.0, "auto_refresh": False},
            headers=headers,
        )
        cands3 = client.post("/api/scan/run", json={"provider": "mock"}, headers=headers).json()["candidates"]
        nvda3 = next(c for c in cands3 if c["symbol"] == "NVDA")
        ant3 = next(c for c in cands3 if c["symbol"] == "ANT")

        # NVDA is still OPEN from yesterday -> blocked across days (ACTIVE_POSITION)
        assert nvda3["execute_blocked_code"] == "ACTIVE_POSITION"
        assert nvda3["execute_blocked_badge"] == "已有同向持仓"
        assert (
            client.post(f"/api/candidates/{nvda3['id']}/execute", json={"mode": "PAPER"}, headers=headers).status_code
            == 409
        )

        # ANT was CLOSED yesterday -> allowed on the new trading day!
        assert ant3["execute_blocked_code"] is None
        assert (
            client.post(f"/api/candidates/{ant3['id']}/execute", json={"mode": "PAPER"}, headers=headers).status_code
            == 200
        )

        # Closing NVDA immediately unlocks NVDA on the new day
        assert client.post(f"/api/positions/{nvda_pos_id}/close", json={}, headers=headers).status_code == 200
        cands3_after = client.get("/api/candidates?decision=PENDING", headers=headers).json()["candidates"]
        nvda3_unlocked = next(c for c in cands3_after if c["id"] == nvda3["id"])
        assert nvda3_unlocked["execute_blocked_code"] is None


def test_eod_close_weak_only_keeps_winners_and_cuts_weak_via_api():
    client, headers = _make_client()
    with client:
        # Ensure WEAK_ONLY +10% default is active
        settings = client.get("/api/settings", headers=headers).json()["settings"]
        assert settings["eod_close_mode"] == "WEAK_ONLY"
        assert settings["eod_keep_winner_min_roi_pct"] == 10.0

        cands = client.post("/api/scan/run", json={"provider": "mock"}, headers=headers).json()["candidates"]
        ant = next(c for c in cands if c["symbol"] == "ANT")
        nvda = next(c for c in cands if c["symbol"] == "NVDA")

        pos_ant = client.post(f"/api/candidates/{ant['id']}/execute", json={"mode": "PAPER"}, headers=headers).json()["position"]
        pos_nvda = client.post(f"/api/candidates/{nvda['id']}/execute", json={"mode": "PAPER"}, headers=headers).json()["position"]

        # Push ANT down -5% so ANT becomes a strong winner (+15%~+25% ROI, below +35% TP)
        # Leave NVDA flat/slightly down (< +10% ROI)
        client.post(
            "/api/mock/step",
            json={"action": "shock", "symbol": "ANT", "pct_change": -5.0, "auto_refresh": True},
            headers=headers,
        )
        # Trigger 15:50 ET EOD close check
        eod_res = client.post(
            "/api/mock/step",
            json={"action": "eod_close"},
            headers=headers,
        ).json()
        closed_ids = [p["id"] for p in eod_res["refresh"]["closed_positions"]]

        # Weak NVDA closed with EOD_CLOSE, strong ANT winner kept overnight!
        assert pos_nvda["id"] in closed_ids
        assert pos_ant["id"] not in closed_ids
        closed_nvda = next(p for p in eod_res["refresh"]["closed_positions"] if p["id"] == pos_nvda["id"])
        assert closed_nvda["exit_reason"] == "EOD_CLOSE"

        # Now switch to ALL mode and trigger EOD check -> even strong ANT winner closes!
        assert client.put("/api/settings", json={"eod_close_mode": "ALL"}, headers=headers).status_code == 200
        eod_all = client.post("/api/mock/step", json={"action": "eod_close"}, headers=headers).json()
        assert any(p["id"] == pos_ant["id"] and p["exit_reason"] == "EOD_CLOSE" for p in eod_all["refresh"]["closed_positions"])


