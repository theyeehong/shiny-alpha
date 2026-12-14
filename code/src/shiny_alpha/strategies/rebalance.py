"""Decision schedules and backward-only calendar anchors."""

from bisect import bisect_right
from calendar import monthrange
from datetime import date, timedelta


def shift_months(day: date, months: int) -> date:
    ordinal = day.year * 12 + day.month - 1 + months
    year, month = divmod(ordinal, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def month_end_shift(day: date, months: int) -> date:
    shifted = shift_months(day.replace(day=1), months)
    return shifted.replace(day=monthrange(shifted.year, shifted.month)[1])


def session_on_or_before(sessions: list[date], anchor: date) -> date:
    index = bisect_right(sessions, anchor) - 1
    if index < 0:
        raise ValueError("Insufficient calendar history for the requested momentum window.")
    return sessions[index]


def scheduled_decision(day: date, next_session: date | None, frequency: str) -> bool:
    if next_session is None:
        return False
    if frequency == "daily":
        return True
    if frequency == "monthly":
        return (day.year, day.month) != (next_session.year, next_session.month)
    if frequency == "quarterly":
        return (day.year, (day.month - 1) // 3) != (next_session.year, (next_session.month - 1) // 3)
    if frequency == "weekly":
        return day.isocalendar()[:2] != next_session.isocalendar()[:2]
    raise ValueError("Decision frequency must be daily, weekly, monthly or quarterly.")


def is_month_end_close(day: date, next_session: date | None) -> bool:
    if next_session is not None:
        return scheduled_decision(day, next_session, "monthly")
    # Only infer a terminal month-end when every remaining day is a weekend.
    weekdays_to_next = (1, 1, 1, 1, 3, 2, 1)
    following_weekday = day + timedelta(days=weekdays_to_next[day.weekday()])
    return following_weekday.month != day.month


def month_end_sessions(sessions):
    return [day for index, day in enumerate(sessions)
            if is_month_end_close(day, sessions[index + 1] if index + 1 < len(sessions) else None)]
