"""Pure decision helpers. No network, no Telegram: easy to unit test."""

import re
from datetime import datetime

MODES = ("off", "draft", "auto")

_SENSITIVE = re.compile(
    r"\b(otp|password|passwd|pin|cvv|upi|bank|account\s*(no|number)|a/c|paise|paisa|paytm|"
    r"gpay|phonepe|payment|pay|loan|udhaar|udhar|aadhaar|aadhar|pan\s*card|verification|"
    r"login\s*code|emergency|hospital)\b"
    r"|₹|\$\s?\d|\b\d{4,8}\b|ओटीपी|पैसे|पैसा|पासवर्ड",
    re.IGNORECASE,
)

_DURATION = re.compile(r"(\d+)([mhd])")
_UNITS = {"m": 60, "h": 3600, "d": 86400}


def is_sensitive(text: str) -> bool:
    """True if a message should be handled by the human, never auto-answered."""
    return bool(_SENSITIVE.search(text))


def parse_duration(value: str) -> int:
    """'30m' / '2h' / '1d' -> seconds."""
    match = _DURATION.fullmatch(value.lower())
    if not match or int(match[1]) == 0:
        raise ValueError("Time aise likho: 30m, 2h, 1d")
    return int(match[1]) * _UNITS[match[2]]


def parse_quiet(value: str) -> tuple[int, int]:
    """'23-7' -> (23, 7)."""
    start, _, end = value.partition("-")
    if not (start.isdecimal() and end.isdecimal() and int(start) < 24 and int(end) < 24):
        raise ValueError("Quiet hours aise likho: 23-7")
    return int(start), int(end)


def in_quiet_hours(spec: str, now: datetime) -> bool:
    if not spec:
        return False
    start, end = parse_quiet(spec)
    if start <= end:
        return start <= now.hour < end
    return now.hour >= start or now.hour < end


def parse_clock(value: str) -> str:
    """Validate and normalise 'H:MM' to 'HH:MM'."""
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        raise ValueError("Time aise likho: 22:30") from None


def summary_due(at: str, last_date: str, now: datetime) -> bool:
    return bool(at) and now.strftime("%H:%M") >= at and last_date != now.date().isoformat()
