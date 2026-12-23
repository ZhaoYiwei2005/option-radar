"""Deterministic stateful Mock MarketDataProvider with Black-Scholes option pricing."""

from __future__ import annotations

import copy
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from app.providers.base import MarketDataProvider, OptionChain, OptionContract, StockQuote


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_price(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    option_type: str,
    r: float = 0.042,
) -> float:
    """Black-Scholes theoretical option price."""
    if t_years <= 1e-6:
        if option_type == "call":
            return max(0.0, spot - strike)
        return max(0.0, strike - spot)
    sigma = max(0.05, sigma)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(max(spot, 1e-6) / max(strike, 1e-6)) + (r + 0.5 * sigma * sigma) * t_years) / (
        sigma * sqrt_t
    )
    d2 = d1 - sigma * sqrt_t
    disc = math.exp(-r * t_years)
    if option_type == "call":
        return max(0.01, spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2))
    return max(0.01, strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1))


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    offset = (4 - first.weekday()) % 7  # Friday == 4
    return first + timedelta(days=offset + 14)


def _next_trading_day(d: date) -> date:
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _initial_trading_date() -> date:
    # Deterministic weekday anchor derived from today (or Monday if weekend)
    today = datetime.now(timezone.utc).date()
    while today.weekday() >= 5:
        today -= timedelta(days=1)
    return today


# Base fixture scenarios covering bullish leaders, bearish laggards, earnings blackout, and neutral names
_INITIAL_STOCKS: dict[str, dict[str, Any]] = {
    "QQQ": {"spot": 520.00, "chg_pct": 0.40, "rvol": 1.05, "iv": 0.21, "oi": 15000, "earnings_days": None},
    "SPY": {"spot": 600.00, "chg_pct": 0.32, "rvol": 1.02, "iv": 0.16, "oi": 22000, "earnings_days": None},
    # Strong Bullish candidates (RS >= +2%, spot > vwap, rvol >= 1.3)
    "NVDA": {"spot": 146.50, "chg_pct": 4.20, "rvol": 2.35, "iv": 0.48, "oi": 8500, "earnings_days": 38},
    "META": {"spot": 628.00, "chg_pct": 3.45, "rvol": 1.92, "iv": 0.34, "oi": 4200, "earnings_days": 29},
    "PLTR": {"spot": 84.20, "chg_pct": 4.85, "rvol": 2.15, "iv": 0.56, "oi": 6400, "earnings_days": 42},
    # Strong Bearish candidates (RS <= -2%, spot < vwap, rvol >= 1.3)
    "ANT": {"spot": 138.20, "chg_pct": -3.90, "rvol": 2.40, "iv": 0.44, "oi": 3800, "earnings_days": 34},
    "SMCI": {"spot": 42.60, "chg_pct": -4.60, "rvol": 2.25, "iv": 0.62, "oi": 5100, "earnings_days": 26},
    "TSLA": {"spot": 342.00, "chg_pct": -3.15, "rvol": 1.85, "iv": 0.52, "oi": 9200, "earnings_days": 24},
    # Earnings blackout candidate (strong move, but earnings in 3 days => MUST be filtered out!)
    "AAPL": {"spot": 238.50, "chg_pct": 3.80, "rvol": 2.10, "iv": 0.28, "oi": 12000, "earnings_days": 3},
    # Neutral / non-qualifying names
    "MSFT": {"spot": 445.00, "chg_pct": 0.65, "rvol": 1.00, "iv": 0.24, "oi": 7200, "earnings_days": 31},
    "AMZN": {"spot": 226.00, "chg_pct": 1.10, "rvol": 1.15, "iv": 0.30, "oi": 6100, "earnings_days": 35},
    "GOOGL": {"spot": 192.00, "chg_pct": -0.40, "rvol": 0.95, "iv": 0.27, "oi": 5800, "earnings_days": 33},
    "AVGO": {"spot": 218.00, "chg_pct": 1.35, "rvol": 1.18, "iv": 0.38, "oi": 3400, "earnings_days": 40},
    "AMD": {"spot": 124.00, "chg_pct": -1.10, "rvol": 1.10, "iv": 0.42, "oi": 6500, "earnings_days": 22},
    "MSTR": {"spot": 365.00, "chg_pct": 0.90, "rvol": 1.12, "iv": 0.78, "oi": 4500, "earnings_days": 45},
    "COIN": {"spot": 268.00, "chg_pct": -0.80, "rvol": 1.04, "iv": 0.64, "oi": 3900, "earnings_days": 39},
    "NFLX": {"spot": 910.00, "chg_pct": 0.50, "rvol": 0.92, "iv": 0.32, "oi": 2400, "earnings_days": 27},
    "CRM": {"spot": 334.00, "chg_pct": 0.20, "rvol": 0.88, "iv": 0.31, "oi": 2800, "earnings_days": 50},
    "ORCL": {"spot": 176.00, "chg_pct": 0.75, "rvol": 1.05, "iv": 0.33, "oi": 3100, "earnings_days": 48},
    "MU": {"spot": 102.00, "chg_pct": -0.95, "rvol": 1.08, "iv": 0.46, "oi": 4900, "earnings_days": 19},
    "QCOM": {"spot": 162.00, "chg_pct": 0.15, "rvol": 0.90, "iv": 0.33, "oi": 2700, "earnings_days": 36},
    "ARM": {"spot": 148.00, "chg_pct": 0.95, "rvol": 1.15, "iv": 0.50, "oi": 2600, "earnings_days": 32},
    "CRWD": {"spot": 368.00, "chg_pct": 0.40, "rvol": 0.96, "iv": 0.40, "oi": 2100, "earnings_days": 55},
    "PANW": {"spot": 194.00, "chg_pct": -0.50, "rvol": 0.93, "iv": 0.35, "oi": 2300, "earnings_days": 44},
    "SHOP": {"spot": 112.00, "chg_pct": 0.85, "rvol": 1.02, "iv": 0.45, "oi": 3600, "earnings_days": 41},
    "UBER": {"spot": 68.50, "chg_pct": -0.60, "rvol": 1.01, "iv": 0.37, "oi": 4400, "earnings_days": 37},
    "SNOW": {"spot": 168.00, "chg_pct": 0.30, "rvol": 0.91, "iv": 0.44, "oi": 2500, "earnings_days": 49},
    "HOOD": {"spot": 42.00, "chg_pct": 1.20, "rvol": 1.22, "iv": 0.58, "oi": 5400, "earnings_days": 30},
    "RKLB": {"spot": 26.50, "chg_pct": 0.80, "rvol": 1.10, "iv": 0.68, "oi": 3200, "earnings_days": 46},
    "ALAB": {"spot": 118.00, "chg_pct": -0.70, "rvol": 1.06, "iv": 0.55, "oi": 1800, "earnings_days": 43},
    "NBIS": {"spot": 34.00, "chg_pct": 0.60, "rvol": 1.04, "iv": 0.65, "oi": 1900, "earnings_days": 52},
}


class MockMarketDataProvider(MarketDataProvider):
    """In-memory controllable market simulator for tests, offline dev, and UI demos."""

    name = "mock"

    def __init__(self, start_date: Optional[date] = None) -> None:
        self._start_date = start_date or _initial_trading_date()
        self.reset()

    def reset(self) -> dict[str, Any]:
        self._current_date: date = self._start_date
        self._empty_scan_mode: bool = False
        self._stocks: dict[str, dict[str, Any]] = {}
        self._base_expirations: list[str] = self._build_expirations(self._start_date)

        for sym, cfg in _INITIAL_STOCKS.items():
            entry = copy.deepcopy(cfg)
            spot = float(entry["spot"])
            chg = float(entry["chg_pct"])
            prev_close = round(spot / (1.0 + chg / 100.0), 2)
            # Ensure bullish sits cleanly above VWAP and bearish cleanly below VWAP
            if chg > 1.5:
                vwap = round(spot * 0.992, 2)
                day_low = round(spot * 0.985, 2)
                day_high = round(spot * 1.006, 2)
            elif chg < -1.5:
                vwap = round(spot * 1.008, 2)
                day_high = round(spot * 1.015, 2)
                day_low = round(spot * 0.994, 2)
            else:
                vwap = round(spot * 1.000, 2)
                day_high = round(spot * 1.008, 2)
                day_low = round(spot * 0.992, 2)

            earnings_date = None
            if entry["earnings_days"] is not None:
                earnings_date = (
                    self._start_date + timedelta(days=int(entry["earnings_days"]))
                ).isoformat()

            self._stocks[sym] = {
                "symbol": sym,
                "spot": spot,
                "prev_close": prev_close,
                "day_chg_pct": chg,
                "day_high": day_high,
                "day_low": day_low,
                "vwap": vwap,
                "rvol": float(entry["rvol"]),
                "iv": float(entry["iv"]),
                "oi": int(entry["oi"]),
                "earnings_date": earnings_date,
                "volume": int(10_000_000 * float(entry["rvol"])),
                "avg_volume": 10_000_000,
                "corrupt_quotes": False,
            }
        return self.get_state_summary()

    @staticmethod
    def _build_expirations(anchor: date) -> list[str]:
        exps: set[date] = set()
        # Add weekly Fridays + standard monthly 3rd Fridays across next 90 days
        d = anchor
        for _ in range(14):
            days_to_fri = (4 - d.weekday()) % 7
            fri = d + timedelta(days=days_to_fri)
            if (fri - anchor).days >= 7:
                exps.add(fri)
            d = fri + timedelta(days=1)
        for m_offset in range(0, 5):
            y = anchor.year + ((anchor.month - 1 + m_offset) // 12)
            m = ((anchor.month - 1 + m_offset) % 12) + 1
            tf = _third_friday(y, m)
            if tf > anchor:
                exps.add(tf)
        return sorted(x.isoformat() for x in exps)

    def get_current_market_date(self) -> date:
        return self._current_date

    def set_empty_scan_mode(self, enabled: bool) -> dict[str, Any]:
        self._empty_scan_mode = bool(enabled)
        return self.get_state_summary()

    def set_corrupt_quotes(self, symbol: str, corrupt: bool) -> None:
        sym = symbol.upper()
        if sym in self._stocks:
            self._stocks[sym]["corrupt_quotes"] = corrupt

    def advance_days(self, days: int = 1) -> dict[str, Any]:
        """Advance simulated market date by `days` trading days with mild deterministic drift."""
        for _ in range(max(1, days)):
            self._current_date = _next_trading_day(self._current_date)
            for sym, st in self._stocks.items():
                prev = st["spot"]
                # Mild deterministic drift (+/-0.25%) so time-stop / DTE-stop tests don't accidentally hit stops
                drift = 0.001 if sym in {"QQQ", "SPY"} else 0.0
                new_spot = round(prev * (1.0 + drift), 2)
                st["prev_close"] = prev
                st["spot"] = new_spot
                st["day_chg_pct"] = round(((new_spot - prev) / prev) * 100.0, 2)
                st["vwap"] = round((prev + new_spot) / 2.0, 2)
                st["day_high"] = round(max(prev, new_spot) * 1.003, 2)
                st["day_low"] = round(min(prev, new_spot) * 0.997, 2)
        return self.get_state_summary()

    def apply_shock(self, symbol: str, pct_change: float) -> dict[str, Any]:
        """Inject an intraday price shock (e.g. ANT -8% or NVDA +6%) to test stop/TP rules."""
        sym = symbol.strip().upper()
        if sym not in self._stocks:
            # Dynamically materialize unknown ticker so any symbol can be shocked
            self._stocks[sym] = {
                "symbol": sym,
                "spot": 100.0,
                "prev_close": 100.0,
                "day_chg_pct": 0.0,
                "day_high": 101.0,
                "day_low": 99.0,
                "vwap": 100.0,
                "rvol": 1.5,
                "iv": 0.40,
                "oi": 3000,
                "earnings_date": None,
                "volume": 15_000_000,
                "avg_volume": 10_000_000,
                "corrupt_quotes": False,
            }
        st = self._stocks[sym]
        old_spot = st["spot"]
        new_spot = round(max(1.0, old_spot * (1.0 + pct_change / 100.0)), 2)
        st["spot"] = new_spot
        st["day_chg_pct"] = round(((new_spot - st["prev_close"]) / st["prev_close"]) * 100.0, 2)
        st["day_high"] = round(max(st["day_high"], new_spot), 2)
        st["day_low"] = round(min(st["day_low"], new_spot), 2)
        st["vwap"] = round((st["vwap"] + new_spot) / 2.0, 2)
        st["rvol"] = round(max(st["rvol"], 2.0), 2)
        return self.get_state_summary()

    def get_state_summary(self) -> dict[str, Any]:
        return {
            "market_date_et": self._current_date.isoformat(),
            "empty_scan_mode": self._empty_scan_mode,
            "tracked_symbols": {
                sym: {"spot": st["spot"], "day_chg_pct": st["day_chg_pct"]}
                for sym, st in self._stocks.items()
                if sym in {"QQQ", "SPY", "NVDA", "META", "PLTR", "ANT", "SMCI", "TSLA", "AAPL"}
            },
        }

    def get_stock_quote(self, symbol: str) -> Optional[StockQuote]:
        sym = symbol.strip().upper()
        st = self._stocks.get(sym)
        if not st:
            return None
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if self._empty_scan_mode:
            # Neutral choppy session: every ticker hugs QQQ with low RVOL
            spot = st["spot"]
            return StockQuote(
                symbol=sym,
                spot=spot,
                prev_close=spot,
                day_chg_pct=0.20,
                day_high=round(spot * 1.004, 2),
                day_low=round(spot * 0.996, 2),
                vwap=spot,
                volume=8_000_000,
                avg_volume=10_000_000,
                rvol=0.80,
                earnings_date=st["earnings_date"],
                timestamp_utc=now,
            )
        return StockQuote(
            symbol=sym,
            spot=st["spot"],
            prev_close=st["prev_close"],
            day_chg_pct=st["day_chg_pct"],
            day_high=st["day_high"],
            day_low=st["day_low"],
            vwap=st["vwap"],
            volume=st["volume"],
            avg_volume=st["avg_volume"],
            rvol=st["rvol"],
            earnings_date=st["earnings_date"],
            timestamp_utc=now,
        )

    def get_expirations(self, symbol: str) -> list[str]:
        if symbol.strip().upper() not in self._stocks:
            return []
        # Include any active future expirations plus newly generated ones if date advanced far
        future = [e for e in self._base_expirations if date.fromisoformat(e) > self._current_date]
        extra = self._build_expirations(self._current_date)
        return sorted(set(future) | set(extra))

    def _generate_strikes(self, spot: float) -> list[float]:
        step = 5.0 if spot >= 50.0 else 2.5 if spot >= 25.0 else 1.0
        center = round(spot / step) * step
        strikes = [round(center + i * step, 2) for i in range(-14, 15)]
        return [s for s in strikes if s > 0]

    def _build_contract(
        self,
        symbol: str,
        st: dict[str, Any],
        option_type: str,
        expiration: str,
        strike: float,
        t_years: float,
    ) -> OptionContract:
        if st.get("corrupt_quotes"):
            return OptionContract(
                symbol=symbol,
                option_type=option_type,
                expiration=expiration,
                strike=strike,
                bid=None,
                ask=None,
                mid=None,
                last=0.0,
                implied_volatility=None,
                open_interest=st["oi"],
                volume=0,
                is_valid_quote=False,
            )
        theo = _bs_price(st["spot"], strike, t_years, st["iv"], option_type)
        # Realistic tight liquid bid/ask spread (~2.5% to 4% of mid, min $0.05)
        half_spread = max(0.03, round(theo * 0.018, 2))
        bid = round(max(0.01, theo - half_spread), 2)
        ask = round(max(bid + 0.02, theo + half_spread), 2)
        mid = round((bid + ask) / 2.0, 2)
        # OI peaks near ATM and decays further out
        moneyness = abs(strike - st["spot"]) / max(st["spot"], 1.0)
        oi = max(250, int(st["oi"] * math.exp(-moneyness * 4.5)))
        return OptionContract(
            symbol=symbol,
            option_type=option_type,
            expiration=expiration,
            strike=strike,
            bid=bid,
            ask=ask,
            mid=mid,
            last=mid,
            implied_volatility=round(st["iv"], 4),
            open_interest=oi,
            volume=max(50, int(oi * 0.35)),
            is_valid_quote=True,
        )

    def get_option_chain(self, symbol: str, expiration: str) -> Optional[OptionChain]:
        sym = symbol.strip().upper()
        st = self._stocks.get(sym)
        if not st:
            return None
        exp_date = date.fromisoformat(expiration)
        dte = max(0, (exp_date - self._current_date).days)
        t_years = dte / 365.0
        strikes = self._generate_strikes(st["spot"])
        calls = [
            self._build_contract(sym, st, "call", expiration, k, t_years)
            for k in strikes
        ]
        puts = [
            self._build_contract(sym, st, "put", expiration, k, t_years)
            for k in strikes
        ]
        return OptionChain(symbol=sym, expiration=expiration, calls=calls, puts=puts)

    def get_spread_quotes(
        self,
        symbol: str,
        option_type: str,
        expiration: str,
        long_strike: float,
        short_strike: float,
    ) -> Optional[tuple[OptionContract, OptionContract]]:
        """Price exact strikes directly even if spot moved far away from initial strike grid."""
        sym = symbol.strip().upper()
        st = self._stocks.get(sym)
        if not st:
            return None
        exp_date = date.fromisoformat(expiration)
        dte = max(0, (exp_date - self._current_date).days)
        t_years = dte / 365.0
        otype = option_type.lower()
        long_leg = self._build_contract(sym, st, otype, expiration, long_strike, t_years)
        short_leg = self._build_contract(sym, st, otype, expiration, short_strike, t_years)
        return long_leg, short_leg
