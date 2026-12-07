"""treatmentnotify's alarm snooze (lib/plugins/treatmentnotify.js), on alarm.py and api.py loaded directly."""

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent / "custom_components" / "nightscout_extended"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses need the module registered
    spec.loader.exec_module(module)
    return module


api = sys.modules.get("ns_api") or _load("ns_api", "api.py")
alarm = _load("ns_alarm", "alarm.py")

NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
TEN = timedelta(minutes=10)
ON = {"enabled": True, "include_boluses_over": 0.0}


def _t(minutes_ago, event_type="Meal Bolus", *, entered_by=None, insulin=None, announcement=False, uid=None):
    return api.Treatment(uid=uid or f"{event_type}-{minutes_ago}", time=NOW - timedelta(minutes=minutes_ago),
                         event_type=event_type, entered_by=entered_by, insulin_number=insulin,
                         announcement=announcement)


def _until(treatments, mbg=None, snooze=ON):
    return alarm.treatment_snooze_until(sorted(treatments, key=lambda t: t.time), mbg, snooze, NOW)


def test_no_snooze_where_the_site_does_not_run_treatmentnotify():
    assert _until([_t(1)], snooze={"enabled": False, "include_boluses_over": 0.0}) is None
    assert _until([_t(1)], snooze=None) is None


def test_a_recent_treatment_snoozes_until_it_is_ten_minutes_old():
    assert _until([_t(1)]) == NOW - timedelta(minutes=1) + TEN
    # isCurrent: under 10 minutes old; at exactly 10 minutes it no longer snoozes.
    almost = _t(0, uid="almost")
    almost.time = NOW - TEN + timedelta(milliseconds=1)
    assert _until([almost]) == NOW + timedelta(milliseconds=1)
    assert _until([_t(10)]) is None
    assert _until([_t(11)]) is None


def test_only_the_newest_treatment_not_in_the_future_counts():
    # A future treatment is not the last entry (sandbox.js lastEntry); the current one before it still snoozes.
    assert _until([_t(2), _t(-5, "Temp Basal")]) == NOW - timedelta(minutes=2) + TEN
    # An old treatment behind a newer, not current one: the newest decides, and it is not current.
    assert _until([_t(5), _t(-30)]) == NOW - timedelta(minutes=5) + TEN
    assert _until([_t(15), _t(12, "Note")]) is None


@pytest.mark.parametrize(("entered_by", "event_type", "snoozes"), [
    ("loop://iPhone", "Temp Basal", False),
    ("openaps://edison", "Temp Basal", False),
    ("openaps://edison", "Correction Bolus", True),
    ("loop://iPhone", "BG Check", True),
    ("loop://iPhone", "Carb Correction", True),
    ("loop://iPhone", "Meal Bolus", True),
    ("xloop://iPhone", "Temp Basal", True),  # only enteredBy starting with the prefix is automated
    ("careportal", "Temp Basal", True),
    (None, "Site Change", True),
])
def test_automated_treatments_count_only_for_manual_types(entered_by, event_type, snoozes):
    until = _until([_t(1, event_type, entered_by=entered_by)])
    assert until == (NOW - timedelta(minutes=1) + TEN if snoozes else None)


def test_an_automated_treatment_does_not_hide_the_manual_one_before_it():
    treatments = [_t(3, "BG Check"), _t(1, "Temp Basal", entered_by="loop://iPhone")]
    assert _until(treatments) == NOW - timedelta(minutes=3) + TEN


def test_an_announcement_never_snoozes_even_over_a_current_treatment():
    assert _until([_t(1, "Announcement", announcement=True)]) is None
    assert _until([_t(3), _t(1, "Announcement", announcement=True)]) is None
    # An announcement before the newest treatment does not matter.
    assert _until([_t(3, "Announcement", announcement=True), _t(1)]) == NOW - timedelta(minutes=1) + TEN


def test_a_recent_meter_bg_snoozes_only_with_a_last_treatment():
    mbg = NOW - timedelta(minutes=2)
    assert _until([], mbg) is None
    # The last treatment may be old: a current meter BG is enough (checkNotifications mbgCurrent).
    assert _until([_t(600, "Site Change")], mbg) == mbg + TEN
    assert _until([_t(600, "Announcement", announcement=True)], mbg) is None
    # The later of the two current times decides.
    assert _until([_t(5)], mbg) == mbg + TEN
    assert _until([_t(1)], mbg) == NOW - timedelta(minutes=1) + TEN
    assert _until([_t(600)], NOW - TEN) is None
    assert _until([_t(600)], NOW + timedelta(minutes=1)) is None


@pytest.mark.parametrize(("event_type", "insulin", "floor", "snoozes"), [
    ("Meal Bolus", 0.4, 0.5, False),
    ("Meal Bolus", 0.5, 0.5, True),  # includeBolusesOver: kept from the floor up (>=)
    ("Correction Bolus", 0.4, 0.5, False),
    ("Correction Bolus", 0.0, 0.0, True),
    ("Correction Bolus", -1.0, 0.0, False),
    ("Meal Bolus", None, 5.0, True),  # insulin not a number: lodash isNumber fails, no floor applies
    ("Bolus Wizard", 0.1, 5.0, True),  # only Meal and Correction Boluses are floored
    ("Snack Bolus", 0.1, 5.0, True),
])
def test_bolus_floor(event_type, insulin, floor, snoozes):
    until = _until([_t(1, event_type, insulin=insulin)], snooze={"enabled": True, "include_boluses_over": floor})
    assert until == (NOW - timedelta(minutes=1) + TEN if snoozes else None)


def test_a_floored_out_bolus_leaves_the_treatment_before_it_as_last():
    snooze = {"enabled": True, "include_boluses_over": 1.0}
    assert _until([_t(4, "BG Check"), _t(1, insulin=0.5)], snooze=snooze) == NOW - timedelta(minutes=4) + TEN
    assert _until([_t(40, "BG Check"), _t(1, insulin=0.5)], snooze=snooze) is None
    assert _until([_t(4, "Announcement", announcement=True), _t(1, insulin=0.5)], snooze=snooze) is None


UNKNOWN = {"enabled": True, "include_boluses_over": None}


def test_unknown_floor_snoozes_only_when_every_floor_would():
    # A bolus alone: a floor above its insulin leaves no treatment, so the server may alarm.
    assert _until([_t(1, insulin=2.0)], snooze=UNKNOWN) is None
    assert _until([_t(1, "Correction Bolus", insulin=0.0)], snooze=UNKNOWN) is None
    # Treatments no floor applies to snooze as with a known floor.
    assert _until([_t(1, "Carb Correction")], snooze=UNKNOWN) == NOW - timedelta(minutes=1) + TEN
    assert _until([_t(1, insulin=None)], snooze=UNKNOWN) == NOW - timedelta(minutes=1) + TEN
    # A current BG Check before the bolus snoozes at every floor: until the earlier of the two ends.
    assert _until([_t(4, "BG Check"), _t(1, insulin=2.0)], snooze=UNKNOWN) == NOW - timedelta(minutes=4) + TEN
    # Two boluses: at a floor between them the newer goes and the older, current one stays last.
    assert _until([_t(4, insulin=3.0), _t(1, insulin=1.0)], snooze=UNKNOWN) is None
    # A current meter BG snoozes whichever treatment is last, if one is left at every floor.
    mbg = NOW - timedelta(minutes=2)
    assert _until([_t(600, "Site Change"), _t(1, insulin=2.0)], mbg, snooze=UNKNOWN) == mbg + TEN
    assert _until([_t(600, "Announcement", announcement=True), _t(1, insulin=2.0)], mbg, snooze=UNKNOWN) is None


def test_the_page_alarm_is_none_while_snoozed_and_returns_after():
    settings = {"site_flags": {"urgent_low": True, "low": True, "high": True, "urgent_high": True},
                "site_thresholds_mgdl": {"urgent_low": 55, "low": 80, "high": 180, "urgent_high": 250}}
    simple = ("urgent_low", NOW + TEN)
    snooze = NOW + timedelta(minutes=3)
    args = (simple, None, None, 40, NOW, settings)
    assert alarm.evaluate_page_alarm(*args, NOW, snooze) == ("none", snooze)
    assert alarm.evaluate_page_alarm(*args, NOW, NOW + timedelta(minutes=30)) == ("none", NOW + TEN)
    assert alarm.evaluate_page_alarm(*args, NOW, None) == ("urgent_low", NOW + TEN)
    assert alarm.evaluate_page_alarm(*args, snooze, snooze) == ("urgent_low", NOW + TEN)
    # No alarm, nothing to snooze.
    assert alarm.evaluate_page_alarm((None, None), None, None, 120, NOW, settings, NOW, snooze) == ("none", None)


@pytest.mark.parametrize(("rows", "expected"), [
    ([], None),
    ([{"type": "mbg", "mbg": 120, "date": 1}], datetime.fromtimestamp(0.001, timezone.utc)),
    # Any entry with a truthy mbg is a meter BG (dataloader.js loadEntries), whatever its type.
    ([{"type": "sgv", "sgv": 100, "mbg": 130, "date": 2000}], datetime.fromtimestamp(2, timezone.utc)),
    ([{"type": "mbg", "mbg": "0", "date": 3000}], datetime.fromtimestamp(3, timezone.utc)),  # "0" is truthy
    ([{"type": "mbg", "mbg": 0, "date": 3000}], None),
    ([{"type": "mbg", "mbg": "", "date": 3000}], None),
    ([{"type": "mbg", "mbg": None, "date": 3000}], None),
    ([{"type": "mbg", "mbg": False, "date": 3000}], None),
    ([{"type": "mbg", "date": 3000}], None),
    ([{"type": "sgv", "sgv": 100, "date": 3000}], None),
    ([{"type": "mbg", "mbg": 120, "date": True}], None),
    ([{"type": "mbg", "mbg": 120}], None),
    ([{"mbg": 120, "date": 1000}, {"mbg": 90, "date": 5000}, "junk"], datetime.fromtimestamp(5, timezone.utc)),
])
def test_parse_mbg_time(rows, expected):
    assert api.parse_mbg_time(rows, NOW) == expected


def test_parse_mbg_time_skips_the_future_and_fails_closed():
    future = int((NOW + timedelta(seconds=1)).timestamp() * 1000)
    assert api.parse_mbg_time([{"mbg": 120, "date": future}], NOW) is None
    with pytest.raises(api.NightscoutConnectionError):
        api.parse_mbg_time({"status": 500}, NOW)


def test_treatment_keeps_numeric_insulin_and_announcement_as_stored():
    rows = [
        {"_id": "a", "created_at": "2026-01-01T11:59:00Z", "eventType": "Correction Bolus", "insulin": 0},
        {"_id": "b", "created_at": "2026-01-01T11:58:00Z", "eventType": "Meal Bolus", "insulin": "2"},
        {"_id": "c", "created_at": "2026-01-01T11:57:00Z", "eventType": "Meal Bolus", "insulin": True},
        {"_id": "d", "created_at": "2026-01-01T11:56:00Z", "eventType": "Announcement", "isAnnouncement": True},
        # autoSnoozeAlarms tests !isAnnouncement: any truthy value is an announcement.
        {"_id": "e", "created_at": "2026-01-01T11:55:00Z", "eventType": "Note", "isAnnouncement": "true"},
        {"_id": "f", "created_at": "2026-01-01T11:54:00Z", "eventType": "Note", "isAnnouncement": 0},
        {"_id": "g", "created_at": "2026-01-01T11:53:00Z", "eventType": "Note", "isAnnouncement": ""},
    ]
    parsed = {t.uid: t for t in api.parse_treatments(rows)}
    assert parsed["a"].insulin_number == 0
    assert parsed["b"].insulin_number is None
    assert parsed["c"].insulin_number is None
    assert parsed["d"].announcement is True
    assert parsed["e"].announcement is True
    assert parsed["f"].announcement is False
    assert parsed["g"].announcement is False
