"""Formatting shared by the agent-usage popup and its status script."""

import calendar
from datetime import UTC, date, datetime, time


class UsageError(RuntimeError):
    """A fetch, a file or an answer failed; the message is shown as it is."""


def format_reset_relative(iso_str: str) -> str:
    """Reset time as a relative duration: '1d 2h', '2h 5m', '5m', or 'now'."""
    delta = datetime.fromisoformat(iso_str) - datetime.now(UTC)
    total_minutes = int(delta.total_seconds() / 60)
    if total_minutes < 0:
        return "now"
    total_hours, minutes = divmod(total_minutes, 60)
    if total_hours >= 24:
        days, hours = divmod(total_hours, 24)
        return f"{days}d {hours}h"
    if total_hours > 0:
        return f"{total_hours}h {minutes}m"
    return f"{minutes}m"


def format_reset_compact(iso_str: str) -> str:
    """Reset time as a compact h:mm duration for waybar: '2:15', '0:45', or '0:00'."""
    delta = datetime.fromisoformat(iso_str) - datetime.now(UTC)
    total_minutes = max(0, int(delta.total_seconds() / 60))
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}:{minutes:02d}"


def format_reset_absolute(iso_str: str) -> str:
    """Reset time as a local day and time (e.g., 'Fri 10:59 AM')."""
    return datetime.fromisoformat(iso_str).astimezone().strftime("%a %-I:%M %p")


def reset_in_future(iso_str: str | None) -> bool:
    """True if a reset timestamp is present and still ahead of now."""
    return bool(iso_str) and datetime.fromisoformat(iso_str) > datetime.now(UTC)


def describe_reset(iso_str: str) -> str:
    """'resets Fri 10:59 AM (2h 5m)', or 'resets now' once the window has passed."""
    relative = format_reset_relative(iso_str)
    if relative == "now":
        return "resets now"
    return f"resets {format_reset_absolute(iso_str)} ({relative})"


def format_date_relative(date_str: str) -> str:
    """A YYYY-MM-DD date (taken as UTC midnight) as a relative duration."""
    target = datetime.combine(date.fromisoformat(date_str), time(), tzinfo=UTC)
    delta = target - datetime.now(UTC)
    total_hours = int(delta.total_seconds() / 3600)
    if total_hours < 0:
        return "now"
    if total_hours >= 24:
        days, hours = divmod(total_hours, 24)
        return f"{days}d {hours}h"
    minutes = int((delta.total_seconds() % 3600) / 60)
    return f"{total_hours}h {minutes}m"


def format_date_absolute(date_str: str) -> str:
    """A YYYY-MM-DD date as a short readable date (e.g., 'Apr 3')."""
    return date.fromisoformat(date_str).strftime("%b %-d")


def describe_charge_date(date_str: str) -> str:
    """'Oct 7 (19d 22h)'."""
    return f"{format_date_absolute(date_str)} ({format_date_relative(date_str)})"


def roll_charge_date(date_str: str, today: date | None = None) -> str:
    """The first monthly charge on or after today, counted from a known charge date.

    The billing day is the known date's day, clamped to short months (31 -> Feb 28).
    """
    today = today or datetime.now().astimezone().date()
    known = date.fromisoformat(date_str)
    charge, months = known, 0
    while charge < today:
        months += 1
        years, month0 = divmod(known.month - 1 + months, 12)
        year, month = known.year + years, month0 + 1
        charge = date(year, month, min(known.day, calendar.monthrange(year, month)[1]))
    return charge.isoformat()


def severity(pct: float) -> str:
    """CSS class for a utilization percentage: low / medium / high."""
    if pct > 95:
        return "high"
    if pct >= 80:
        return "medium"
    return "low"
