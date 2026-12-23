"""Yahoo Finance (yfinance) MarketDataProvider with TTL caching, retries, and stale-quote hygiene."""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yfinance as yf

from app.providers.base import MarketDataProvider, OptionChain, OptionContract, StockQuote

logger = logging.getLogger(__name__)
NY_TZ = ZoneInfo("America/New_York")


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> int:
    f = _safe_float(val)
    return int(f) if f is not None and f >= 0 else 0


class _TTLCache:
    def __init__(self) -> None:
        self._store: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return False, None
            expires_at, val = entry
            if now > expires_at:
                self._store.pop(key, None)
                return False, None
            return True, val

    def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        with self._lock:
            self._store[key] = (time.monotonic() + ttl_seconds, value)


class YFinanceMarketDataProvider(MarketDataProvider):
    """Free Yahoo Finance market data provider (~15m delayed options, zero API key required)."""

    name = "yfinance"

    def __init__(
        self,
        quote_ttl_seconds: float = 60.0,
        chain_ttl_seconds: float = 90.0,
        earnings_ttl_seconds: float = 21600.0,
        max_retries: int = 2,
    ) -> None:
        self._cache = _TTLCache()
        self._quote_ttl = quote_ttl_seconds
        self._chain_ttl = chain_ttl_seconds
        self._earnings_ttl = earnings_ttl_seconds
        self._max_retries = max_retries

    def get_current_market_date(self) -> date:
        return datetime.now(NY_TZ).date()

    def _retry(self, fn, label: str):
        last_exc: Optional[Exception] = None
        for attempt in range(self._max_retries + 1):
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < self._max_retries:
                    is_rate_limit = "rate limit" in str(exc).lower() or "429" in str(exc)
                    backoff = (1.5 if is_rate_limit else 0.4) * (attempt + 1)
                    time.sleep(backoff)
        logger.warning("yfinance %s failed after retries: %s", label, last_exc)
        return None

    def get_earnings_date(self, symbol: str) -> Optional[str]:
        sym = symbol.strip().upper()
        cache_key = f"earnings:{sym}"
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        today = self.get_current_market_date()
        earnings_iso: Optional[str] = None
        try:
            ticker = yf.Ticker(sym)
            cal = ticker.calendar
            if isinstance(cal, dict):
                raw = cal.get("Earnings Date")
                candidates: list[date] = []
                if isinstance(raw, (list, tuple)):
                    for item in raw:
                        if hasattr(item, "date"):
                            candidates.append(item.date())
                        elif isinstance(item, date):
                            candidates.append(item)
                elif hasattr(raw, "date"):
                    candidates.append(raw.date())
                elif isinstance(raw, date):
                    candidates.append(raw)
                future = sorted(d for d in candidates if d >= today)
                if future:
                    earnings_iso = future[0].isoformat()
        except Exception:  # noqa: BLE001
            earnings_iso = None

        self._cache.set(cache_key, earnings_iso, self._earnings_ttl)
        return earnings_iso

    def get_stock_quote(self, symbol: str) -> Optional[StockQuote]:
        sym = symbol.strip().upper()
        cache_key = f"quote:{sym}"
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        def _fetch() -> Optional[StockQuote]:
            ticker = yf.Ticker(sym)
            # Fetch 1-month daily bars for prev_close and 20-day avg volume
            daily = ticker.history(period="1mo", interval="1d", auto_adjust=False)
            if daily is None or daily.empty:
                return None

            last_bar = daily.iloc[-1]
            spot = _safe_float(last_bar.get("Close"))
            day_high = _safe_float(last_bar.get("High"))
            day_low = _safe_float(last_bar.get("Low"))
            day_vol = _safe_float(last_bar.get("Volume")) or 0.0

            if len(daily) >= 2:
                prev_close = _safe_float(daily.iloc[-2].get("Close"))
                prior_vols = daily.iloc[:-1]["Volume"].dropna()
                avg_vol = float(prior_vols.tail(20).mean()) if len(prior_vols) > 0 else day_vol
            else:
                prev_close = _safe_float(last_bar.get("Open")) or spot
                avg_vol = day_vol

            # Intraday 5m bars for live spot, VWAP, and intraday range
            vwap: Optional[float] = None
            try:
                intraday = ticker.history(period="1d", interval="5m", auto_adjust=False)
                if intraday is not None and not intraday.empty:
                    i_close = _safe_float(intraday.iloc[-1].get("Close"))
                    if i_close and i_close > 0:
                        spot = i_close
                    i_high = _safe_float(intraday["High"].max())
                    i_low = _safe_float(intraday["Low"].min())
                    if i_high and i_high > 0:
                        day_high = i_high
                    if i_low and i_low > 0:
                        day_low = i_low
                    i_vol_sum = float(intraday["Volume"].fillna(0).sum())
                    if i_vol_sum > 0:
                        typical = (intraday["High"] + intraday["Low"] + intraday["Close"]) / 3.0
                        vwap_val = float((typical * intraday["Volume"].fillna(0)).sum() / i_vol_sum)
                        vwap = _safe_float(vwap_val)
                        # Pace-adjust intraday RVOL if market is mid-session
                        bars_elapsed = max(1, len(intraday))
                        total_bars = 78.0  # 6.5 hours * 12 five-min bars/hr
                        pace_factor = min(1.0, bars_elapsed / total_bars)
                        if avg_vol > 0 and pace_factor > 0:
                            expected_vol_so_far = max(1.0, avg_vol * pace_factor)
                            rvol = i_vol_sum / expected_vol_so_far
                        else:
                            rvol = 1.0
                        day_vol = max(day_vol, i_vol_sum)
                    else:
                        rvol = (day_vol / avg_vol) if avg_vol > 0 else 1.0
                else:
                    rvol = (day_vol / avg_vol) if avg_vol > 0 else 1.0
            except Exception:  # noqa: BLE001
                rvol = (day_vol / avg_vol) if avg_vol > 0 else 1.0

            if not spot or spot <= 0:
                return None
            if not prev_close or prev_close <= 0:
                prev_close = spot
            if not day_high or day_high <= 0:
                day_high = spot
            if not day_low or day_low <= 0:
                day_low = spot
            if not vwap or vwap <= 0:
                vwap = (day_high + day_low + spot) / 3.0

            day_chg_pct = ((spot - prev_close) / prev_close) * 100.0
            return StockQuote(
                symbol=sym,
                spot=round(spot, 4),
                prev_close=round(prev_close, 4),
                day_chg_pct=round(day_chg_pct, 2),
                day_high=round(day_high, 4),
                day_low=round(day_low, 4),
                vwap=round(vwap, 4),
                volume=round(day_vol, 2),
                avg_volume=round(avg_vol, 2),
                rvol=round(max(0.0, rvol), 2),
                earnings_date=None,
                timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )

        quote = self._retry(_fetch, f"quote({sym})")
        if quote is not None:
            self._cache.set(cache_key, quote, self._quote_ttl)
        return quote

    def get_expirations(self, symbol: str) -> list[str]:
        sym = symbol.strip().upper()
        cache_key = f"exp:{sym}"
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        def _fetch() -> list[str]:
            ticker = yf.Ticker(sym)
            exps = list(ticker.options or [])
            return sorted(str(e) for e in exps)

        result = self._retry(_fetch, f"expirations({sym})") or []
        if result:
            self._cache.set(cache_key, result, self._chain_ttl)
        return result

    @staticmethod
    def _parse_chain_df(
        symbol: str, option_type: str, expiration: str, df
    ) -> list[OptionContract]:
        contracts: list[OptionContract] = []
        if df is None or df.empty:
            return contracts
        for _, row in df.iterrows():
            strike = _safe_float(row.get("strike"))
            if strike is None or strike <= 0:
                continue
            bid = _safe_float(row.get("bid"))
            ask = _safe_float(row.get("ask"))
            last = _safe_float(row.get("lastPrice"))
            iv = _safe_float(row.get("impliedVolatility"))
            oi = _safe_int(row.get("openInterest"))
            vol = _safe_int(row.get("volume"))

            # Strict bid/ask sanity check so dirty/after-hours 0.00 quotes never trigger false stop-losses
            valid = (
                bid is not None
                and ask is not None
                and bid >= 0.0
                and ask > 0.0
                and ask >= bid
                and (bid > 0.0 or ask <= 0.15)
            )
            mid = round((bid + ask) / 2.0, 4) if valid and bid is not None and ask is not None else None
            contracts.append(
                OptionContract(
                    symbol=symbol,
                    option_type=option_type,
                    expiration=expiration,
                    strike=round(strike, 4),
                    bid=bid,
                    ask=ask,
                    mid=mid,
                    last=last,
                    implied_volatility=round(iv, 4) if iv is not None else None,
                    open_interest=oi,
                    volume=vol,
                    is_valid_quote=valid,
                )
            )
        return contracts

    def get_option_chain(self, symbol: str, expiration: str) -> Optional[OptionChain]:
        sym = symbol.strip().upper()
        cache_key = f"chain:{sym}:{expiration}"
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        def _fetch() -> Optional[OptionChain]:
            ticker = yf.Ticker(sym)
            raw = ticker.option_chain(expiration)
            if raw is None:
                return None
            calls = self._parse_chain_df(sym, "call", expiration, raw.calls)
            puts = self._parse_chain_df(sym, "put", expiration, raw.puts)
            return OptionChain(symbol=sym, expiration=expiration, calls=calls, puts=puts)

        chain = self._retry(_fetch, f"option_chain({sym},{expiration})")
        if chain is not None:
            self._cache.set(cache_key, chain, self._chain_ttl)
        return chain
