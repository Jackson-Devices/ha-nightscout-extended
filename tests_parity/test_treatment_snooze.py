"""The glucose alarm entity against stock Nightscout's own page while a recent treatment snoozes alarms (#19).

treatmentnotify (lib/plugins/treatmentnotify.js) runs wherever Care Portal does. While the newest treatment it
counts, or the newest meter BG, is less than 10 minutes old, and that treatment is not an announcement, the server
snoozes every alarm: it acknowledges a raised alarm before sending it, and clears one its page already shows.

Each case starts its own stock server (the server's acknowledgements outlast a case), writes the case's treatments
and meter BGs, waits until the page's own data holds them, then writes an urgent low reading. The alarm the page
raises, read from the browser, must be the state of the glucose alarm entity. Home Assistant runs with the bolus
floor the server uses (TREATMENTNOTIFY_INCLUDE_BOLUSES_OVER, unset: 0), which Nightscout does not serve; without it
Home Assistant must never show less alarm than the page.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.const import CONF_TREATMENT_BOLUS_FLOOR, CONF_USE_API_SECRET, DOMAIN
from custom_components.nightscout_extended.release import behaviour_for

from .conftest import ROOT, SLOT, STATE_DIR, report
from .stock_site import Browser, second_site

CARD = ROOT / "custom_components" / "nightscout_extended" / "www" / "nightscout-glucose-card.js"
DEVICE = "treatment-snooze"
SNOOZE_SLOT = SLOT + 5
SNOOZE_URL = f"http://127.0.0.1:{1337 + SNOOZE_SLOT}"
# Stock's default thresholds, simplealarms only: an urgent low reading raises "Urgent LOW" and nothing else.
SITE = "site:mg/dl:260:180:80:55:colors:simple"
LOW = 40

# (minutes before the reading, treatment fields); meter BGs as minutes before the reading.
CASES = {
    "no treatment": ([], [], "alarm"),
    "meal bolus 1 min before": ([(1, {"eventType": "Meal Bolus", "insulin": 1, "carbs": 10})], [], "snoozed"),
    "meal bolus 11 min before": ([(11, {"eventType": "Meal Bolus", "insulin": 1, "carbs": 10})], [], "alarm"),
    "loop temp basal": ([(1, {"eventType": "Temp Basal", "enteredBy": "loop://iPhone", "duration": 30,
                              "absolute": 0.5})], [], "alarm"),
    "openaps correction bolus": ([(1, {"eventType": "Correction Bolus", "enteredBy": "openaps://rig",
                                       "insulin": 0.5})], [], "snoozed"),
    "announcement": ([(1, {"eventType": "Announcement", "isAnnouncement": True, "notes": "parity"})], [], "alarm"),
    "announcement after a bolus": ([(3, {"eventType": "Correction Bolus", "insulin": 0.5}),
                                    (1, {"eventType": "Announcement", "isAnnouncement": True, "notes": "parity"})],
                                   [], "alarm"),
    "bg check": ([(1, {"eventType": "BG Check", "glucose": 70, "glucoseType": "Finger", "units": "mg/dl"})], [],
                 "snoozed"),
    "meter bg with an older treatment": ([(12, {"eventType": "Note", "notes": "parity"})], [2], "snoozed"),
    "meter bg alone": ([], [2], "alarm"),
}
# The server loads only the last 15 minutes of treatments written after it started (dataloader.js loadTreatments);
# every case's treatments are newer than that.


def _profile() -> str:
    return (STATE_DIR / "profile").read_text()


def _version() -> str:
    return (STATE_DIR / "version").read_text().strip()


def _runs_here() -> bool:
    try:
        return _profile() == "mgdl-default"
    except FileNotFoundError:
        return False


def _now() -> datetime:
    """Now, in whole milliseconds: what the stored ISO strings and `date` numbers can hold."""
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _stamp(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ms(at: datetime) -> int:
    return round(at.timestamp() * 1000)


def _page_alarm(observed: dict):
    """The alarm the page shows (its `alarming` class), with the level of the one alarm event of the default group."""
    if "alarming" not in observed["classes"]:
        return None
    events = [event for event in observed["alarms"]
              if event["event"] != "clear_alarm" and event.get("group") in (None, "default")]
    if len(events) != 1:
        return "?", str(observed["alarms"])
    title = str(events[0].get("title"))
    return ("urgent" if events[0]["event"] == "urgent_alarm" else "warning",
            "HIGH" if "HIGH" in title else "LOW" if "LOW" in title else None)


ENTITY = {None: "none", ("urgent", "LOW"): "urgent_low"}


def _enable_alarm(hass: HomeAssistant, entry) -> None:
    """The glucose alarm sensor starts disabled; enable it as a user would, before setup."""
    er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{SNOOZE_URL}_glucose_alarm", config_entry=entry,
                                           suggested_object_id="parity_glucose_alarm")


async def _entity(hass: HomeAssistant, entry) -> tuple[str | None, str | None]:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get("sensor.parity_glucose_alarm")
    return (state.state, state.attributes.get("snoozed_until")) if state else (None, None)


@pytest.mark.skipif(not _runs_here(), reason="the treatment snooze runs on the mgdl-default lane")
@pytest.mark.parametrize("case", list(CASES))
async def test_glucose_alarm_entity_follows_the_treatment_snooze(hass: HomeAssistant, case, tmp_path):
    treatments, mbgs, expected = CASES[case]
    mismatches = []
    with second_site(SITE, _version(), tmp_path / "snooze-state", SNOOZE_SLOT, DEVICE) as site:
        status = site.request("GET", "/api/v1/status.json")
        assert "treatmentnotify" in status["settings"]["enable"], "the site does not run treatmentnotify"
        entry = MockConfigEntry(domain=DOMAIN, unique_id=SNOOZE_URL, title="Parity",
                                data={CONF_URL: SNOOZE_URL, CONF_API_KEY: site.secret, CONF_USE_API_SECRET: True},
                                options={CONF_TREATMENT_BOLUS_FLOOR: 0})
        entry.add_to_hass(hass)
        _enable_alarm(hass, entry)
        assert await hass.config_entries.async_setup(entry.entry_id), "integration failed to set up against stock"
        await hass.async_block_till_done()
        browser = Browser()
        try:
            browser("open", base=SNOOZE_URL, card=str(CARD), timezone="Etc/UTC")
            now = _now()
            written = []
            for minutes, fields in treatments:
                at = now - timedelta(minutes=minutes)
                site.request("POST", "/api/v1/treatments", {"created_at": _stamp(at), "enteredBy": "parity",
                                                            **fields})
                written.append({"eventType": fields["eventType"], "mills": _ms(at)})
            mbg_times = []
            for minutes in mbgs:
                at = now - timedelta(minutes=minutes)
                site.request("POST", "/api/v1/entries", [{"type": "mbg", "mbg": 70, "date": _ms(at),
                                                          "dateString": _stamp(at), "device": DEVICE}])
                mbg_times.append(_ms(at))
            browser("holds", treatments=written, mbgs=mbg_times)

            browser("mark")
            site.write_reading(LOW, now)
            page = browser("observe", text=None)["alarms"]
            assert page["latest"] == LOW, f"the page shows {page['latest']}, not {LOW}"
            page_alarm = _page_alarm(page)
            if (page_alarm is None) != (expected == "snoozed"):
                mismatches.append({"case": case, "what": "stock page", "expected": expected, "page": page_alarm,
                                   "events": page["alarms"]})
            state, snoozed = await _entity(hass, entry)
            if state != ENTITY.get(page_alarm):
                mismatches.append({"case": case, "what": "entity", "page": page_alarm, "entity": state})
            if (snoozed is not None) != (page_alarm is None):
                mismatches.append({"case": case, "what": "snoozed_until", "page": page_alarm, "snoozed": snoozed})
            if snoozed is not None:
                # Until the newest current time is 10 minutes old (treatmentnotify.js isCurrent).
                ends = max([w["mills"] for w in written] + mbg_times) + 600_000
                if _ms(datetime.fromisoformat(snoozed)) != ends:
                    mismatches.append({"case": case, "what": "snooze end", "snoozed": snoozed, "expected": ends})

            # Without the floor (Nightscout does not serve it) Home Assistant may show more alarm, never less.
            hass.config_entries.async_update_entry(entry, options={})
            await hass.async_block_till_done()
            unknown, _ = await _entity(hass, entry)
            # 14.1.0 has no floor: there every bolus counts, and Home Assistant knows it (release.py).
            bolus = behaviour_for(_version()).treatment_bolus_floor and any(
                f["eventType"] in ("Meal Bolus", "Correction Bolus") and "insulin" in f for _, f in treatments)
            if page_alarm is not None and unknown != ENTITY.get(page_alarm):
                mismatches.append({"case": case, "what": "entity without floor hides an alarm", "page": page_alarm,
                                   "entity": unknown})
            if page_alarm is None and unknown != ("urgent_low" if bolus and not mbgs else "none"):
                mismatches.append({"case": case, "what": "entity without floor", "entity": unknown})
        finally:
            browser.close()
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
    print(f"{case} on {_version()}: page {page_alarm}, entity {state}, without floor {unknown}")
    assert not mismatches, report(mismatches)


@pytest.mark.skipif(not _runs_here(), reason="the treatment snooze runs on the mgdl-default lane")
async def test_a_treatment_after_the_alarm_clears_page_and_entity(hass: HomeAssistant, tmp_path):
    with second_site(SITE, _version(), tmp_path / "snooze-state", SNOOZE_SLOT, DEVICE) as site:
        entry = MockConfigEntry(domain=DOMAIN, unique_id=SNOOZE_URL, title="Parity",
                                data={CONF_URL: SNOOZE_URL, CONF_API_KEY: site.secret, CONF_USE_API_SECRET: True},
                                options={CONF_TREATMENT_BOLUS_FLOOR: 0})
        entry.add_to_hass(hass)
        _enable_alarm(hass, entry)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        browser = Browser()
        try:
            browser("open", base=SNOOZE_URL, card=str(CARD), timezone="Etc/UTC")
            browser("mark")
            site.write_reading(LOW, datetime.now(timezone.utc))
            page = browser("observe", text=None)["alarms"]
            assert _page_alarm(page) == ("urgent", "LOW"), f"the page raised {page['alarms']}"
            assert (await _entity(hass, entry))[0] == "urgent_low"

            at = _now()
            site.request("POST", "/api/v1/treatments", {"created_at": _stamp(at), "enteredBy": "parity",
                                                        "eventType": "Carb Correction", "carbs": 15})
            # The server snoozes the raised alarm and sends clear_alarm (notifications.js ack with sendClear).
            browser("cleared")
            browser("holds", treatments=[{"eventType": "Carb Correction", "mills": _ms(at)}], mbgs=[])
            state, snoozed = await _entity(hass, entry)
            assert state == "none", f"the page cleared its alarm, the entity shows {state}"
            assert _ms(datetime.fromisoformat(snoozed)) == _ms(at) + 600_000
        finally:
            browser.close()
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
