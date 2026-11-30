"""Open-now logic. Hours are local Las Vegas times; a close at or before the open means after midnight."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

VEGAS = ZoneInfo("America/Los_Angeles")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def _spans(day_hours):
    """Yield (open_min, close_min) with close_min possibly past 1440 (after midnight)."""
    for open_s, close_s in day_hours:
        start, end = _minutes(open_s), _minutes(close_s)
        if end <= start:
            end += 24 * 60
        yield start, end


def local_time(at=None):
    """Return an aware Las Vegas datetime for an optional datetime (naive means Las Vegas time); with none, now."""
    if at is None:
        return datetime.now(VEGAS)
    return at.replace(tzinfo=VEGAS) if at.tzinfo is None else at.astimezone(VEGAS)


def is_24h(hours):
    """True if every day has a span of 24 hours or more (the same rule open_status uses for closes_at None)."""
    return all(any(end - start >= 1440 for start, end in _spans(hours.get(day, []))) for day in DAYS)


def open_status(hours, when):
    """Return (open_now, closes_at) for a restaurant's weekly hours at `when` (an aware Las Vegas datetime).

    closes_at is the closing moment as a local ISO-8601 datetime with offset (for example
    "2026-10-17T02:00:00-07:00"), so an after-midnight close keeps its date; None when closed or open 24 hours.
    """
    now = when.hour * 60 + when.minute
    today = DAYS[when.weekday()]
    yesterday = DAYS[(when.weekday() - 1) % 7]
    candidates = [(start, end) for start, end in _spans(hours.get(today, []))]
    # Yesterday's late opening that runs past midnight, shifted onto today's clock.
    candidates += [(start - 1440, end - 1440) for start, end in _spans(hours.get(yesterday, [])) if end > 1440]
    for start, end in candidates:
        if start <= now < end:
            if end - start >= 1440:  # open 24 hours: there is no closing time
                return True, None
            midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
            # Wall-clock arithmetic on purpose: hours are local clock times, so "04:00" stays 04:00 across DST.
            closes = (midnight + timedelta(minutes=end)).isoformat(timespec="seconds")
            return True, closes
    return False, None
