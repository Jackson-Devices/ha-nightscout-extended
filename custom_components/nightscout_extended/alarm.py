"""Read-only threshold indication following Nightscout simple alarms."""

from datetime import UTC, datetime, timedelta
from math import floor, isfinite
from typing import Any

_FRESHNESS = timedelta(minutes=10)


def _scale_mgdl(value: float, units: str, mgdl_per_mmol: float) -> float:
    """simplealarms' scaleMgdl: mmol tenths by the connected release's MMOL_TO_MGDL (release.py)."""
    if units == "mmol":
        scaled = value / mgdl_per_mmol * 10
        whole = floor(scaled)
        # JavaScript Math.round rounds ties toward positive infinity.
        return (whole + (scaled - whole >= 0.5)) / 10
    return value


def evaluate_simple_alarm(
    mgdl: float | None,
    source_time: datetime | None,
    settings: dict[str, Any] | None,
    now: datetime,
) -> tuple[str | None, datetime | None]:
    """Return the current threshold indication and its UTC freshness deadline."""
    if (
        settings is None
        or mgdl is None
        or not isfinite(mgdl)
        or mgdl <= 39
        or source_time is None
        or source_time > now
        or now - source_time >= _FRESHNESS
    ):
        return None, None

    units = settings["units"]
    thresholds = settings["thresholds_mgdl"]
    enabled = settings["enabled"]
    factor = settings["mgdl_per_mmol"]
    glucose = _scale_mgdl(mgdl, units, factor)
    alarm = "none"
    if enabled["urgent_high"] and glucose > _scale_mgdl(thresholds["urgent_high"], units, factor):
        alarm = "urgent_high"
    elif enabled["high"] and glucose > _scale_mgdl(thresholds["high"], units, factor):
        alarm = "high"

    # Stock makes a second, independent low-side comparison.
    if enabled["urgent_low"] and glucose < _scale_mgdl(thresholds["urgent_low"], units, factor):
        alarm = "urgent_low"
    elif enabled["low"] and glucose < _scale_mgdl(thresholds["low"], units, factor):
        alarm = "low"
    return alarm, source_time.astimezone(UTC) + _FRESHNESS


# Every alarm evaluate_page_alarm names: the glucose alarm sensor's states.
PAGE_ALARMS = ("urgent_high", "high", "warning", "urgent", "low", "urgent_low", "none")

_URGENT, _WARN = 2, 1  # lib/constants.json LEVEL_URGENT, LEVEL_WARN
_SIMPLE_REQUESTS = {"urgent_high": (_URGENT, "high"), "high": (_WARN, "high"),
                    "low": (_WARN, "low"), "urgent_low": (_URGENT, "low")}
_AR2_FRESHNESS_MS = 600_000  # lib/plugins/ar2.js checkNotifications: no alarm once the last SGV is older


def evaluate_page_alarm(
    simple: tuple[str | None, datetime | None],
    forecast_level: int | None,
    forecast_event: str | None,
    latest_mgdl: float | None,
    latest_time: datetime | None,
    settings: dict[str, Any] | None,
    now: datetime,
) -> tuple[str | None, datetime | None]:
    """The alarm Nightscout's page raises for this reading, and until when.

    The server's notifications take the alarm requests of its plugins in their order, AR2 before simplealarms
    (lib/plugins/index.js), and raise the first urgent one, else the first warning (lib/notifications.js
    findHighestAlarm). The page then shows it only if its own alarm switch for that level covers the newest
    reading: an alarm counts as for a high from the target bottom up and for a low up to the target top
    (lib/client/index.js isAlarmForHigh, isAlarmForLow, alarm and urgent_alarm handlers).

    Returns urgent_high, urgent_low or urgent, high, low or warning (an AR2 alarm whose forecast stays within the
    targets), "none", or None when it cannot be told.
    """
    alarm, simple_until = simple
    if settings is None or latest_mgdl is None or latest_time is None or latest_time > now:
        return None, None
    requests: list[tuple[int, str, datetime]] = []
    age_ms = (now - latest_time) / timedelta(milliseconds=1)
    if forecast_level is not None and 0 <= age_ms <= _AR2_FRESHNESS_MS:
        requests.append((forecast_level, forecast_event or "",
                         latest_time.astimezone(UTC) + timedelta(milliseconds=_AR2_FRESHNESS_MS + 1)))
    if alarm in _SIMPLE_REQUESTS and simple_until is not None:
        requests.append((*_SIMPLE_REQUESTS[alarm], simple_until))
    winner = next((r for r in requests if r[0] == _URGENT), None) or next(
        (r for r in requests if r[0] == _WARN), None)
    if winner is None:
        return "none", simple_until
    level, side, until = winner

    flags, thresholds = settings["site_flags"], settings["site_thresholds_mgdl"]
    for_high = latest_mgdl >= thresholds["low"]
    for_low = latest_mgdl <= thresholds["high"]
    if level == _URGENT:
        shown = (for_high and flags["urgent_high"]) or (for_low and flags["urgent_low"])
    else:
        shown = (for_high and flags["high"]) or (for_low and flags["low"])
    if not shown:
        return "none", until
    name = {"high": "high", "low": "low"}.get(side)
    if level == _URGENT:
        return (f"urgent_{name}" if name else "urgent"), until
    return (name or "warning"), until

