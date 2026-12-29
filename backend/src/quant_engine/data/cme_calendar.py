"""CME Globex futures session calendar (Sun 18:00 ET - Fri 17:00 ET + daily maintenance)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_engine.data.calendars import _easter_sunday, _last_weekday, _nth_weekday, _observed

ET_TZ = ZoneInfo("America/New_York")
GLOBEX_EARLY_CLOSE_ET = time(13, 0)
GLOBEX_MAINTENANCE_START = time(17, 0)
GLOBEX_MAINTENANCE_END = time(18, 0)


def cme_full_holidays(year: int) -> set[date]:
    """Return full CME Globex trade-date closures (never rolls next-year Jan 1 onto Dec 31)."""
    holidays: set[date] = {_easter_sunday(year) - timedelta(days=2)}  # Good Friday
    nyd = date(year, 1, 1)
    if nyd.weekday() < 5:
        holidays.add(nyd)
    elif nyd.weekday() == 6:  # Sunday -> Monday observed
        holidays.add(date(year, 1, 2))
    xmas = date(year, 12, 25)
    if xmas.weekday() < 5:
        holidays.add(xmas)
    elif xmas.weekday() == 5:  # Saturday -> Friday observed
        holidays.add(date(year, 12, 24))
    elif xmas.weekday() == 6:  # Sunday -> Monday observed
        holidays.add(date(year, 12, 26))
    return holidays


def cme_early_closes(year: int) -> set[date]:
    """Return weekday CME trade dates with abridged 13:00 ET halts (holidays + early closes)."""
    full = cme_full_holidays(year)
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    candidates = {
        _nth_weekday(year, 1, 0, 3),  # MLK Jr Day
        _nth_weekday(year, 2, 0, 3),  # Presidents Day
        _last_weekday(year, 5, 0),  # Memorial Day
        _observed(date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        thanksgiving,  # Thanksgiving Day
        thanksgiving + timedelta(days=1),  # Black Friday
    }
    if year >= 2022:
        candidates.add(_observed(date(year, 6, 19)))  # Juneteenth
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and date(year, 7, 4).weekday() < 5:
        candidates.add(jul3)
    dec24 = date(year, 12, 24)
    if dec24.weekday() < 5:
        candidates.add(dec24)
    return {d for d in candidates if d.weekday() < 5 and d not in full}


def is_cme_holiday(day: date) -> bool:
    """Return True for full CME Globex trade-date holiday closures."""
    return day in cme_full_holidays(day.year)


def is_cme_early_close(day: date) -> bool:
    """Return True for CME Globex abridged-session / early-close trade dates (13:00 ET halt)."""
    return day in cme_early_closes(day.year)


def _to_et(ts: datetime) -> datetime:
    utc_dt = ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return utc_dt.astimezone(ET_TZ)


def cme_trading_date(ts: datetime) -> date:
    """Return the CME trade date (sessions >= 18:00 ET advance; Sat/Sun roll to Monday)."""
    et_dt = _to_et(ts)
    d = et_dt.date()
    if et_dt.time().replace(tzinfo=None) >= GLOBEX_MAINTENANCE_END:
        d = d + timedelta(days=1)
    if d.weekday() == 5:  # Saturday -> Monday
        d = d + timedelta(days=2)
    elif d.weekday() == 6:  # Sunday -> Monday
        d = d + timedelta(days=1)
    return d


def is_cme_globex_open(ts: datetime) -> bool:
    """Return True when CME Globex energy/metals/FX futures are actively trading.

    Schedule (America/New_York):
    - Closed Saturday all day, Sunday before 18:00 ET, Friday at/after 17:00 ET.
    - Daily maintenance break 17:00 <= t < 18:00 ET (Mon-Thu).
    - Full closures checked against ``cme_trading_date(ts)`` so NYE night closes and
      holiday evenings reopen at 18:00 ET for the next trade date.
    - US abridged holidays, Black Friday, and Christmas Eve halt at 13:00 ET.
    """
    et_dt = _to_et(ts)
    weekday = et_dt.weekday()  # Mon=0 .. Sat=5, Sun=6
    tod = et_dt.time().replace(tzinfo=None)

    if weekday == 5:  # Saturday
        return False
    if weekday == 6 and tod < GLOBEX_MAINTENANCE_END:  # Sunday before 18:00 ET
        return False
    if weekday == 4 and tod >= GLOBEX_MAINTENANCE_START:  # Friday at/after 17:00 ET
        return False
    if GLOBEX_MAINTENANCE_START <= tod < GLOBEX_MAINTENANCE_END:
        return False

    trade_date = cme_trading_date(ts)
    if is_cme_holiday(trade_date):
        return False
    if is_cme_early_close(trade_date) and et_dt.date() == trade_date:
        if tod >= GLOBEX_EARLY_CLOSE_ET:
            return False
    return True
