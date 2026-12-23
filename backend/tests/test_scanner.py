"""Unit tests for multi-direction scanner, earnings filter, spread builder, and empty-day handling."""

from __future__ import annotations

from datetime import date

from app.db import Database
from app.engine.scanner import run_scan
from app.providers.mock_provider import MockMarketDataProvider


def test_multi_direction_scan_and_earnings_filter():
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=date(2026, 6, 1))

    result = run_scan(db, provider, trigger_type="MANUAL")
    candidates = result["candidates"]

    # Should discover both BULLISH (CALL_DEBIT_SPREAD) and BEARISH (PUT_DEBIT_SPREAD) setups
    directions = {c["direction"] for c in candidates}
    strategies = {c["strategy"] for c in candidates}
    assert directions == {"BULLISH", "BEARISH"}
    assert strategies == {"CALL_DEBIT_SPREAD", "PUT_DEBIT_SPREAD"}

    symbols = {c["symbol"] for c in candidates}
    # AAPL has earnings in 3 days in mock fixture => MUST be filtered out
    assert "AAPL" not in symbols
    assert any("AAPL" in note and "财报" in note for note in result["skipped_notes"])

    # Neutral tickers must not appear
    assert "MSFT" not in symbols
    assert "GOOGL" not in symbols

    # Validate spread quality gates on every persisted candidate
    for c in candidates:
        assert 28 <= c["dte"] <= 45
        assert 25.0 <= c["debit_pct_of_width"] <= 46.0
        assert c["long_oi"] >= 300 and c["short_oi"] >= 300
        assert c["recommended_contracts"] >= 1
        assert c["rr_ratio"] >= 1.1
        if c["direction"] == "BEARISH":
            assert c["long_strike"] > c["short_strike"]
            assert c["invalidation_price"] > c["spot_price"]
        else:
            assert c["long_strike"] < c["short_strike"]
            assert c["invalidation_price"] < c["spot_price"]
        # High-priced stocks use $5 strike grid
        if c["spot_price"] >= 50.0:
            assert c["long_strike"] % 5.0 == 0
            assert c["short_strike"] % 5.0 == 0

    # Scores must be descending and capped by max_candidates_per_scan
    scores = [c["score"] for c in candidates]
    assert scores == sorted(scores, reverse=True)
    assert len(candidates) <= 6

    # Verify SIGNAL notification was emitted
    notifs = db.list_notifications(limit=10)
    assert len(notifs) == 1
    assert notifs[0]["level"] == "SIGNAL"
    db.close()


def test_empty_scan_emits_cash_day_notification():
    db = Database(":memory:", initial_provider="mock")
    provider = MockMarketDataProvider(start_date=date(2026, 6, 1))
    provider.set_empty_scan_mode(True)

    result = run_scan(db, provider, trigger_type="SCHEDULED")
    assert result["candidates"] == []
    assert result["scan_run"]["candidates_found"] == 0
    assert "空仓" in (result["scan_run"]["note"] or "")

    notifs = db.list_notifications(limit=10)
    assert len(notifs) == 1
    assert notifs[0]["level"] == "INFO"
    assert "空仓" in notifs[0]["title"]
    db.close()
