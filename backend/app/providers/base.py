"""Abstract MarketDataProvider contract so live feeds (Tradier/Alpaca/Polygon) plug in cleanly."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date
from typing import Optional


@dataclass
class StockQuote:
    symbol: str
    spot: float
    prev_close: float
    day_chg_pct: float
    day_high: float
    day_low: float
    vwap: float
    volume: float
    avg_volume: float
    rvol: float
    earnings_date: Optional[str]
    timestamp_utc: str
    is_stale: bool = False


@dataclass
class OptionContract:
    symbol: str
    option_type: str  # 'call' | 'put'
    expiration: str   # 'YYYY-MM-DD'
    strike: float
    bid: Optional[float]
    ask: Optional[float]
    mid: Optional[float]
    last: Optional[float]
    implied_volatility: Optional[float]
    open_interest: int
    volume: int
    is_valid_quote: bool = True


@dataclass
class OptionChain:
    symbol: str
    expiration: str
    calls: list[OptionContract]
    puts: list[OptionContract]


class MarketDataProvider(ABC):
    """Unified interface for stock quotes, expirations, and option chains."""

    name: str = "base"

    @abstractmethod
    def get_current_market_date(self) -> date:
        """Return the active US market trading date (America/New_York)."""

    @abstractmethod
    def get_stock_quote(self, symbol: str) -> Optional[StockQuote]:
        """Fetch latest equity quote, VWAP, RVOL, and upcoming earnings date."""

    def get_earnings_date(self, symbol: str) -> Optional[str]:
        """Optional lazy earnings-date lookup to minimize rate-limited API calls."""
        return None

    @abstractmethod
    def get_expirations(self, symbol: str) -> list[str]:
        """Return available option expiration dates ('YYYY-MM-DD') sorted ascending."""

    @abstractmethod
    def get_option_chain(self, symbol: str, expiration: str) -> Optional[OptionChain]:
        """Fetch call and put contracts for a single expiration date."""

    def get_spread_quotes(
        self,
        symbol: str,
        option_type: str,
        expiration: str,
        long_strike: float,
        short_strike: float,
    ) -> Optional[tuple[OptionContract, OptionContract]]:
        """Lookup the two legs of a vertical spread."""
        chain = self.get_option_chain(symbol, expiration)
        if not chain:
            return None
        contracts = chain.calls if option_type.lower() == "call" else chain.puts
        by_strike = {round(c.strike, 4): c for c in contracts}
        long_leg = by_strike.get(round(long_strike, 4))
        short_leg = by_strike.get(round(short_strike, 4))
        if not long_leg or not short_leg:
            return None
        return long_leg, short_leg
