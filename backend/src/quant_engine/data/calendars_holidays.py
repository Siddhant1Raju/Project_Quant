"""NYSE and NSE holiday calendars and trading-day helpers."""

from __future__ import annotations

from datetime import date, timedelta


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm returning Easter Sunday date."""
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
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d: date) -> date:
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def nyse_holidays(year: int) -> set[date]:
    """Return observed NYSE full market holidays for a given calendar year."""
    holidays = {
        _observed(date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),  # MLK Jr Day (3rd Monday Jan)
        _nth_weekday(year, 2, 0, 3),  # Presidents Day (3rd Monday Feb)
        _easter_sunday(year) - timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),  # Memorial Day (last Monday May)
        _observed(date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day (1st Monday Sep)
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving (4th Thursday Nov)
        _observed(date(year, 12, 25)),
    }
    if year >= 2022:
        holidays.add(_observed(date(year, 6, 19)))  # Juneteenth
    next_ny = _observed(date(year + 1, 1, 1))
    if next_ny.year == year:
        holidays.add(next_ny)
    return holidays


def nyse_early_closes(year: int) -> set[date]:
    """Return scheduled 13:00 ET NYSE early close dates (best-effort standard calendar)."""
    holidays = nyse_holidays(year)
    early: set[date] = set()
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    early.add(thanksgiving + timedelta(days=1))  # Day after Thanksgiving
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and jul3 not in holidays and date(year, 7, 4).weekday() < 5:
        early.add(jul3)
    dec24 = date(year, 12, 24)
    if dec24.weekday() < 5 and dec24 not in holidays:
        early.add(dec24)
    return early


def is_nyse_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in nyse_holidays(day.year)


# Curated movable NSE market holidays (extend annually when NSE publishes circulars)
_NSE_VARIABLE_HOLIDAYS: dict[int, set[date]] = {
    2024: {
        date(2024, 3, 8),
        date(2024, 3, 25),
        date(2024, 4, 11),
        date(2024, 4, 17),
        date(2024, 6, 17),
        date(2024, 7, 17),
        date(2024, 11, 1),
        date(2024, 11, 15),
    },
    2025: {
        date(2025, 2, 26),
        date(2025, 3, 14),
        date(2025, 3, 31),
        date(2025, 4, 10),
        date(2025, 4, 14),
        date(2025, 8, 27),
        date(2025, 10, 21),
        date(2025, 10, 22),
        date(2025, 11, 5),
    },
    2026: {
        date(2026, 3, 3),
        date(2026, 3, 26),
        date(2026, 3, 31),
        date(2026, 4, 14),
        date(2026, 5, 28),
        date(2026, 6, 26),
        date(2026, 9, 14),
        date(2026, 10, 20),
        date(2026, 11, 10),
        date(2026, 11, 24),
    },
    2027: {
        date(2027, 3, 22),
        date(2027, 4, 14),
        date(2027, 10, 29),
    },
}


def nse_holidays(year: int) -> set[date]:
    """Return fixed national + curated movable NSE equity trading holidays for a year."""
    fixed = {
        date(year, 1, 26),  # Republic Day
        date(year, 5, 1),  # Maharashtra Day
        date(year, 8, 15),  # Independence Day
        date(year, 10, 2),  # Gandhi Jayanti
        date(year, 12, 25),  # Christmas
        _easter_sunday(year) - timedelta(days=2),  # Good Friday
    }
    return fixed | _NSE_VARIABLE_HOLIDAYS.get(year, set())


def is_nse_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in nse_holidays(day.year)
