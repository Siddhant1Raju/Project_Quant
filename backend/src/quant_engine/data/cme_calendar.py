"""CME Globex futures session calendar (Sun 18:00 ET - Fri 17:00 ET + daily maintenance)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from quant_engine.data.calendars import nyse_holidays

ET_TZ = ZoneInfo("America/New_York")
GLOBEX_MAINTENANCE_START = time(17, 0)
GLOBEX_MAINTENANCE_END = time(18, 0)


def is_cme_holiday(day: date) -> bool:
    """Return True for full CME Globex holiday closures (standard US market holidays)."""
    return day in nyse_holidays(day.year)


def is_cme_globex_open(ts: datetime) -> bool:
    """Return True when CME Globex energy/metals/FX futures are actively trading.

    Schedule (America/New_York):
    - Closed Saturday all day.
    - Closed Sunday before 18:00 ET.
    - Closed Friday at/after 17:00 ET.
    - Daily maintenance break 17:00 <= t < 18:00 ET (Mon-Thu).
    - Full closure on observed US market holidays.
    """
    utc_dt = ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    et_dt = utc_dt.astimezone(ET_TZ)
    weekday = et_dt.weekday()  # Mon=0 .. Sat=5, Sun=6
    tod = et_dt.time().replace(tzinfo=None)

    if is_cme_holiday(et_dt.date()):
        return False
    if weekday == 5:  # Saturday
        return False
    if weekday == 6:  # Sunday opens 18:00 ET
        return tod >= GLOBEX_MAINTENANCE_END
    if weekday == 4 and tod >= GLOBEX_MAINTENANCE_START:  # Friday closes 17:00 ET
        return False
    if GLOBEX_MAINTENANCE_START <= tod < GLOBEX_MAINTENANCE_END:
        return False
    return True


def cme_trading_date(ts: datetime) -> date:
    """Return the CME trade date (sessions starting at 18:00 ET belong to next calendar day)."""
    from datetime import timedelta

    utc_dt = ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    et_dt = utc_dt.astimezone(ET_TZ)
    if et_dt.time().replace(tzinfo=None) >= GLOBEX_MAINTENANCE_END:
        return et_dt.date() + timedelta(days=1)
    return et_dt.date()
