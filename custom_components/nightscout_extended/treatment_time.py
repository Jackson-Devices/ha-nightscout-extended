"""Translate Nightscout treatment timing to Home Assistant instants."""

from datetime import datetime, timedelta, timezone
from math import floor, isfinite
import re
from typing import Any

_JS_WHITESPACE = (
    "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_RADIX = (
    (re.compile(r"0[xX][0-9a-fA-F]+"), 16),
    (re.compile(r"0[oO][0-7]+"), 8),
    (re.compile(r"0[bB][01]+"), 2),
)


def _finite_js_number(value: Any) -> float | None:
    """Finite JavaScript Number() for the JSON values that can reach v1 duration fields."""
    while isinstance(value, list):
        if not value or value == [None]:
            return 0.0
        if len(value) != 1 or isinstance(value[0], bool):
            return None
        value = value[0]
    if value is None:
        return 0.0
    try:
        if isinstance(value, str):
            value = value.strip(_JS_WHITESPACE)
            if not value:
                return 0.0
            for pattern, base in _RADIX:
                if pattern.fullmatch(value):
                    return float(int(value, base))
            if not _DECIMAL.fullmatch(value):
                return None
        elif not isinstance(value, (int, float)):
            return None
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _from_mills(value: Any) -> datetime | None:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip(_JS_WHITESPACE):
        return None
    number = _finite_js_number(value)
    if number is None:
        return None
    try:
        return datetime.fromtimestamp(number / 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def treatment_start(item: dict[str, Any]) -> datetime | None:
    """Use the stored mills if present, then stock's created_at/sysTime order."""
    if "mills" in item:
        return _from_mills(item["mills"])
    for field in ("created_at", "sysTime"):
        if field in item:
            value = item[field]
            if not isinstance(value, str):
                return None
            try:
                when = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return when.replace(microsecond=when.microsecond // 1000 * 1000)
    return _from_mills(item.get("date"))  # Older records read by the integration.


def treatment_end(
    item: dict[str, Any], start: datetime,
) -> tuple[float | None, datetime | None, list[str]]:
    """Resolve duration and the exact end, before HA applies its point display width."""
    invalid = []
    minutes = _finite_js_number(item["duration"]) if "duration" in item else None
    if "duration" in item and minutes is None:
        invalid.append("duration")

    field = "duration"
    milliseconds = None
    if "durationInMilliseconds" in item:
        field = "durationInMilliseconds"
        milliseconds = _finite_js_number(item[field])
        if milliseconds is None:
            invalid.append(field)
        elif milliseconds <= 0:
            milliseconds = None
        elif "duration" not in item:
            minutes = float(floor(milliseconds / 60000 + 0.5))
    elif "duration" in item:
        # Stock 15.0.6 temporary-basal timings use this minute conversion.
        # Keep a malformed value's event as a point while reporting the field.
        milliseconds = (minutes or 0) * 60 * 1000

    if item.get("endmills") is not None:
        end = _from_mills(item["endmills"])
        if end is None:
            invalid.append("endmills")
        return minutes, end, invalid
    if milliseconds is None:
        return minutes, None, invalid
    try:
        return minutes, start + timedelta(milliseconds=milliseconds), invalid
    except (ValueError, OverflowError, OSError):
        invalid.append(field)
        return minutes, None, invalid
