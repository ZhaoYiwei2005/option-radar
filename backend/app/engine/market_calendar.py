"""US equity market calendar (America/New_York, DST-aware, NYSE holidays)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")


def _observed(d: date) -> date:
    """Apply NYSE Saturday->Friday / Sunday->Monday holiday observation rule."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher) for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def nyse_holidays(year: int) -> set[date]:
    """Return standard NYSE full-day market holidays for a given year."""
    good_friday = _easter_sunday(year) - timedelta(days=2)
    holidays = {
        _observed(date(year, 1, 1)),               # New Year's Day
        _nth_weekday(year, 1, 0, 3),               # MLK Jr. Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),               # Presidents' Day (3rd Mon Feb)
        good_friday,                               # Good Friday
        _last_weekday(year, 5, 0),                 # Memorial Day (last Mon May)
        _observed(date(year, 6, 19)),              # Juneteenth
        _observed(date(year, 7, 4)),               # Independence Day
        _nth_weekday(year, 9, 0, 1),               # Labor Day (1st Mon Sep)
        _nth_weekday(year, 11, 3, 4),              # Thanksgiving (4th Thu Nov)
        _observed(date(year, 12, 25)),             # Christmas Day
    }
    # Handle Dec 31 observed when Jan 1 of next year is Saturday
    next_ny = _observed(date(year + 1, 1, 1))
    if next_ny.year == year:
        holidays.add(next_ny)
    return holidays


def is_us_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d not in nyse_holidays(d.year)


def is_nyse_early_close_day(d: date) -> bool:
    """Return True for standard NYSE 1:00 PM ET half-days (July 3, Black Friday, Christmas Eve)."""
    if not is_us_trading_day(d):
        return False
    thanksgiving = _nth_weekday(d.year, 11, 3, 4)
    black_friday = thanksgiving + timedelta(days=1)
    if d == black_friday:
        return True
    if d.month == 12 and d.day == 24:
        return True
    if d.month == 7 and d.day == 3:
        return True
    return False


def is_in_eod_close_window(now_utc: datetime | None = None) -> bool:
    """Return True during the final 10 minutes before NYSE regular close (15:50-16:00 ET,
    or 12:50-13:00 ET on early-close half-days)."""
    now_et = (now_utc or datetime.now(NY_TZ)).astimezone(NY_TZ)
    today = now_et.date()
    if not is_us_trading_day(today):
        return False
    t = now_et.time()
    if is_nyse_early_close_day(today):
        return time(12, 50) <= t < time(13, 0)
    return time(15, 50) <= t < time(16, 0)


def is_third_friday(d: date) -> bool:
    return d.weekday() == 4 and 15 <= d.day <= 21


def next_trading_day(d: date) -> date:
    nxt = d + timedelta(days=1)
    while not is_us_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def count_trading_days_between(start_date: date, end_date: date) -> int:
    """Number of US trading days elapsed after start_date up to and including end_date."""
    if end_date <= start_date:
        return 0
    count = 0
    cur = start_date + timedelta(days=1)
    while cur <= end_date:
        if is_us_trading_day(cur):
            count += 1
        cur += timedelta(days=1)
    return count


def get_market_status(now_utc: datetime | None = None) -> dict[str, Any]:
    """Return current America/New_York time, market session state, and next 09:46 ET scan time."""
    now_et = (now_utc or datetime.now(NY_TZ)).astimezone(NY_TZ)
    today = now_et.date()
    t = now_et.time()

    if not is_us_trading_day(today):
        session = "Closed"
        is_open = False
    elif time(4, 0) <= t < time(9, 30):
        session = "Pre-Market"
        is_open = False
    elif time(9, 30) <= t < time(16, 0):
        session = "Market Open"
        is_open = True
    elif time(16, 0) <= t < time(20, 0):
        session = "After-Hours"
        is_open = False
    else:
        session = "Closed"
        is_open = False

    scan_clock = time(9, 46)
    if is_us_trading_day(today) and t < scan_clock:
        next_scan_dt = datetime.combine(today, scan_clock, tzinfo=NY_TZ)
    else:
        nxt_day = next_trading_day(today)
        next_scan_dt = datetime.combine(nxt_day, scan_clock, tzinfo=NY_TZ)

    seconds_to_next_scan = max(0, int((next_scan_dt - now_et).total_seconds()))

    return {
        "now_et_iso": now_et.isoformat(timespec="seconds"),
        "market_date_et": today.isoformat(),
        "session": session,
        "is_market_open": is_open,
        "is_trading_day": is_us_trading_day(today),
        "next_scan_et_iso": next_scan_dt.isoformat(timespec="seconds"),
        "seconds_to_next_scan": seconds_to_next_scan,
    }
