"""Read-only threshold indication following Nightscout simple alarms."""

from datetime import UTC, datetime, timedelta
from math import floor, inf, isfinite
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

# lib/plugins/timeago.js checkStatus: the glucose freshness sensor's states.
FRESHNESS_STATES = ("current", "warn", "urgent")

# lib/plugins/errorcodes.js code2Display (the same in every release from 14.1.0 to 15.0.9).
_ERROR_CODE_TEXT = {1: "?SN", 2: "?MD", 3: "?NA", 5: "?NC", 6: "?CD", 9: "?AD", 10: "???", 12: "?RF"}

_URGENT, _WARN = 2, 1  # lib/constants.json LEVEL_URGENT, LEVEL_WARN


def _js_number_text(value: float) -> str:
    """JavaScript's String(number) for the values an entry can hold: whole numbers without a decimal point."""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def page_text(mgdl: float | None) -> str | None:
    """What Nightscout's page prints instead of the number for the newest entry, else None (it prints the number).

    lib/client/index.js updateCurrentSGV, the same in every release from 14.1.0 to 15.0.9: 9 prints nothing,
    other values below 39 their CGM error code (errorcodes.toDisplay), 39 up to 40 "LOW", above 400 "HIGH".
    """
    if mgdl is None or not isfinite(mgdl):
        return None
    if mgdl == 9:
        return ""
    if mgdl < 39:
        return _ERROR_CODE_TEXT.get(int(mgdl)) if float(mgdl).is_integer() and int(mgdl) in _ERROR_CODE_TEXT \
            else f"{_js_number_text(mgdl)}??"
    if mgdl < 40:
        return "LOW"
    if mgdl > 400:
        return "HIGH"
    return None


def timeago_status(
    reading_time: datetime | None, limits: dict[str, float | None] | None, now: datetime,
) -> tuple[str | None, datetime | None]:
    """lib/plugins/timeago.js checkStatus for the newest entry, and when it next changes (else None).

    Stale once the entry is more than the limit old, in whole milliseconds as the page counts (`sbx.time -
    mills > mins`), urgent before warn; a disabled limit never applies. With no entry the page says current. The
    page alarms for every status but current (lib/client/index.js checkTimeAgoAlarm). None when the site's
    Time Ago settings cannot be read.
    """
    if limits is None:
        return None, None
    if reading_time is None:
        return "current", None
    age_ms = floor((now - reading_time) / timedelta(milliseconds=1))
    changes = []
    status = "current"
    for name in ("urgent", "warn"):
        minutes = limits[name]
        if minutes is None:
            continue
        limit_ms = minutes * 60000
        if age_ms > limit_ms:
            if status == "current":
                status = name
        else:
            # The first whole millisecond past the limit.
            changes.append(reading_time + timedelta(milliseconds=floor(limit_ms) + 1))
    return status, (min(changes) if changes else None)
_SIMPLE_REQUESTS = {"urgent_high": (_URGENT, "high"), "high": (_WARN, "high"),
                    "low": (_WARN, "low"), "urgent_low": (_URGENT, "low")}
_AR2_FRESHNESS_MS = 600_000  # lib/plugins/ar2.js checkNotifications: no alarm once the last SGV is older


_MANUAL_TREATMENTS = ("BG Check", "Meal Bolus", "Carb Correction", "Correction Bolus")
_FLOORED_BOLUSES = ("Meal Bolus", "Correction Bolus")
_TREATMENT_CURRENT = timedelta(minutes=10)  # lib/plugins/treatmentnotify.js isCurrent


def _snooze_until_for_floor(
    treatments: list[Any], mbg_time: datetime | None, floor: float, now: datetime,
) -> datetime | None:
    """treatmentnotify.js checkNotifications with this includeBolusesOver: until when it snoozes, else None."""
    kept = []
    for treatment in treatments:
        entered = treatment.entered_by
        ok = True
        if entered and (entered.startswith("openaps://") or entered.startswith("loop://")):
            ok = treatment.event_type in _MANUAL_TREATMENTS
        if ok and treatment.insulin_number is not None and treatment.event_type in _FLOORED_BOLUSES:
            ok = treatment.insulin_number >= floor
        if ok:
            kept.append(treatment)
    # sandbox.js lastEntry: the newest not in the future; announcements do not snooze (autoSnoozeAlarms).
    last = next((t for t in reversed(kept) if t.time <= now), None)
    if last is None or last.announcement:
        return None
    current = [when for when in (last.time, mbg_time)
               if when is not None and when <= now and now - when < _TREATMENT_CURRENT]
    return max(current) + _TREATMENT_CURRENT if current else None


def treatment_snooze_until(
    treatments: list[Any], mbg_time: datetime | None, snooze: dict[str, Any] | None, now: datetime,
) -> datetime | None:
    """Until when the server snoozes alarms for a recent treatment (lib/plugins/treatmentnotify.js), else None.

    Treatments automated by OpenAPS or Loop count only if they are of a manual type, and Meal or Correction Boluses
    whose insulin is a number count only from includeBolusesOver up. While the newest remaining treatment, or the
    newest meter BG, is less than 10 minutes old, and that newest treatment is not an announcement, the server snoozes
    every alarm (an urgent snooze, autoSnoozeAlarms) and its page clears it. The server's silence can outlast those
    10 minutes by up to its snooze length, from the moment it acknowledged the alarm; Home Assistant cannot see that
    moment and shows the alarm again once the treatment is no longer recent.

    Nightscout does not serve includeBolusesOver (treatmentnotify is a server-only plugin, so /api/v1/status leaves
    out its settings). With no floor configured in Home Assistant this snoozes only when every floor would: the
    alarm is never hidden where the server may still raise it.
    """
    if not snooze or not snooze["enabled"]:
        return None
    floor = snooze["include_boluses_over"]
    if floor is not None:
        return _snooze_until_for_floor(treatments, mbg_time, floor, now)
    # Each bolus is kept from -inf up to its insulin; these floors give every set of kept treatments there can be.
    floors = {-inf, inf} | {t.insulin_number for t in treatments
                            if t.insulin_number is not None and t.event_type in _FLOORED_BOLUSES}
    until = [_snooze_until_for_floor(treatments, mbg_time, f, now) for f in floors]
    return None if None in until else min(until)


def evaluate_page_alarm(
    simple: tuple[str | None, datetime | None],
    forecast_level: int | None,
    forecast_event: str | None,
    latest_mgdl: float | None,
    latest_time: datetime | None,
    settings: dict[str, Any] | None,
    now: datetime,
    snooze_until: datetime | None = None,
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
    if snooze_until is not None and now < snooze_until:
        # Snoozed for a recent treatment (treatment_snooze_until): no alarm until the snooze ends.
        return "none", min(until, snooze_until)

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

