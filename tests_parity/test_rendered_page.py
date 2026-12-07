"""The glucose card against stock Nightscout's own rendered web page, across swept site thresholds (#14).

For each site configuration below, a second stock server of the release under test is started with those settings
(tests_parity/stock.sh `site:` profile) and its own page is opened in Chromium (tests_parity/js/stock_page.mjs).
Every reading either side of each threshold the server serves is then written to that server, and for each one:

* the page Nightscout serves shows a reading, colours and alarm, read from the browser (computed styles, the
  page's own alarm classes and the alarm events its server sent);
* Home Assistant refreshes from the same server, and the card renders those states in the same browser.

The card's text, the colour behind it and its text colour must equal the page's, and the card's alarm badge and the
glucose alarm entity must show the alarm the page raises. The card is rendered twice: by default (numeric wherever
the page prints LOW or HIGH, owner decision E-1d) and with `limit_text`, whose text must equal the page's for every
reading. The glucose sensor must be the reading written, and the glucose alarm sensor's `page_text` the page's LOW
or HIGH (None where the page prints the number).
Expected values come only from the stock page and server: nothing here knows a
threshold, a colour or an alarm rule. Thresholds are given to the server as a site owner would configure them,
including values it adjusts itself (a target bottom at or above the target top) and, on mmol sites, values it
converts; the comparison uses what it serves.

Each reading is written with two earlier readings of the same value five and ten minutes before it, so the page's
AR2 forecast is flat and its 5-minute averaging sees only that value, and the previous reading's data is deleted
first so no alarm carries over from it (the page's alarm state persists until its server clears it).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.const import CONF_USE_API_SECRET, DOMAIN

from .conftest import HERE, ROOT, SLOT, STATE_DIR, approved_exceptions, node, note_exception, report
from .stock_site import Browser, SecondSite, second_site

CARD = ROOT / "custom_components" / "nightscout_extended" / "www" / "nightscout-glucose-card.js"
DEVICE = "rendered-page-sweep"
# The sweep server runs beside the suite's own server, five slots up (stock.sh PARITY_SLOT).
SWEEP_SLOT = SLOT + 5
SWEEP_URL = f"http://127.0.0.1:{1337 + SWEEP_SLOT}"

# Site settings as configured (stock.sh site:<units>:<BG_HIGH>:<BG_TARGET_TOP>:<BG_TARGET_BOTTOM>:<BG_LOW>:<THEME>),
# grouped by the suite's site profile so each CI cell sweeps its own share in that profile's unit.
SWEEPS = {
    "mgdl-default": [
        "site:mg/dl:260:180:80:55:colors:simple",               # stock's default thresholds, coloured
        "site:mg/dl:200:180:180:70:colorblindfriendly:both",    # bottom = top: the server lowers the bottom
        "site:mg/dl:300:250:60:40:default:predict",             # wide limits, uncoloured, AR2 alarms only
    ],
    "mgdl-custom": [
        "site:mg/dl:181:180:71:70:colors:simple",               # adjacent limits
        "site:mg/dl:250.5:170.5:75.5:60.5:colors:both",         # fractional limits, kept as numbers on mg/dL sites
        "site:mg/dl:150:160:100:110:colorblindfriendly:simple",  # high below top, low above bottom: adjusted
    ],
    "mmol-custom": [
        "site:mmol:13.9:7.8:3.9:3:colors:simple",               # converted to mg/dL by the server
        "site:mmol:22.2:11.1:4.4:3.3:default:both",
        "site:mmol:250:180:4:3:colorblindfriendly:predict",     # mixed units: releases convert differently (D-2)
    ],
}

# The card's badge as (level, side); AR2 alarms whose forecast stays within the targets have no side ("Check BG").
CARD_ALARMS = {"Urgent low alarm": ("urgent", "LOW"), "Low alarm": ("warning", "LOW"),
               "High alarm": ("warning", "HIGH"), "Urgent high alarm": ("urgent", "HIGH"),
               "Urgent alarm: check BG": ("urgent", None), "Alarm: check BG": ("warning", None)}
# The glucose alarm entity's states, by the page's alarm (level, side); "none" where the page raises none.
ENTITY_ALARMS = {("urgent", "LOW"): "urgent_low", ("warning", "LOW"): "low", ("warning", "HIGH"): "high",
                 ("urgent", "HIGH"): "urgent_high", ("urgent", None): "urgent", ("warning", None): "warning",
                 None: "none"}


def _profile() -> str:
    return (STATE_DIR / "profile").read_text()


def _version() -> str:
    return (STATE_DIR / "version").read_text().strip()


def _sweep_ids():
    try:
        return SWEEPS[_profile()]
    except (FileNotFoundError, KeyError):
        return []


@pytest.fixture(params=_sweep_ids() or [pytest.param(None, marks=pytest.mark.skip(
    reason="the threshold sweep runs on the suite's site profiles"))])
def sweep(request, tmp_path):
    with second_site(request.param, _version(), tmp_path / "sweep-state", SWEEP_SLOT, DEVICE) as site:
        yield site


def _daytime_zone(now: datetime) -> str:
    """An IANA zone where `now` is around midday, so the card's default night mode stays off."""
    offset = 12 - now.astimezone(timezone.utc).hour  # -11..12
    return "Etc/GMT" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"


def _readings(thresholds: dict) -> list[float]:
    """Every reading a whole and a tenth of a mg/dL either side of each served threshold, and each threshold,
    plus Nightscout's display limits (39 is LOW, above 400 is HIGH) and every 20 mg/dL from 40 to 400, so AR2's
    own bands are crossed whatever the site's limits."""
    values = {39, 40, 400, 401, *range(40, 401, 20)}
    for limit in thresholds.values():
        for step in (-1, -0.1, 0, 0.1, 1):
            value = round(limit + step, 1)
            if 39 <= value <= 401:
                values.add(int(value) if value == int(value) else value)
    return sorted(values)


def _page_alarm(observed: dict):
    """The alarm the page raised for this reading, or None.

    The page marks a raised alarm with the container class `alarming` (generateAlarm), which it sets only for an
    alarm event its own switches accept; the previous reading's alarm was cleared before this one was written. The
    level is that event's (urgent_alarm or alarm): the container's `urgent` and `warning` classes also carry the
    range colour and the Time Ago state, so they cannot tell it. The side is in the event's title: simplealarms
    titles "Urgent HIGH"; AR2 "Urgent, HIGH", "Warning, LOW predicted" or "Urgent, Check BG" (no side)."""
    events = [event for event in observed["alarms"] if event["event"] != "clear_alarm"]
    if "alarming" not in observed["classes"]:
        return None
    if len(events) != 1:
        return "?", f"{len(events)} alarm events: {events}"
    level = "urgent" if events[0]["event"] == "urgent_alarm" else "warning"
    title = str(events[0].get("title"))
    side = "HIGH" if "HIGH" in title else "LOW" if "LOW" in title else None
    return level, side


async def test_card_matches_the_rendered_stock_page_across_thresholds(
    hass: HomeAssistant, sweep: SecondSite, native_lib,
):
    status = sweep.request("GET", "/api/v1/status.json")
    settings = status["settings"]
    assert status["version"] == _version(), "the sweep server runs a different release"
    thresholds = settings["thresholds"]
    readings = _readings(thresholds)
    approved = approved_exceptions()
    # Nightscout's own numeric display for LOW and HIGH readings (E-1d), from the release's client code.
    numeric = {case["mgdl"]: case["numericText"] for case in node(
        HERE / "js" / "native_display.mjs", {"lib": str(native_lib), "settings": settings, "cases": readings})}

    entry = MockConfigEntry(domain=DOMAIN, unique_id=SWEEP_URL, title="Parity",
                            data={CONF_URL: SWEEP_URL, CONF_API_KEY: sweep.secret, CONF_USE_API_SECRET: True})
    entry.add_to_hass(hass)
    # The glucose alarm sensor starts disabled; enable it as a user would, before setup.
    er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{SWEEP_URL}_glucose_alarm", config_entry=entry,
                                           suggested_object_id="parity_glucose_alarm")
    assert await hass.config_entries.async_setup(entry.entry_id), "integration failed to set up against stock"
    await hass.async_block_till_done()
    coordinator = entry.runtime_data

    browser = Browser()
    mismatches = []
    seen = {"alarms": set(), "paint": set()}
    try:
        opened = browser("open", base=SWEEP_URL, card=str(CARD), timezone=_daytime_zone(datetime.now(timezone.utc)))
        for name in ("alarms", "paint"):
            assert opened[name]["thresholds"] == thresholds, f"the {name} page uses other thresholds"
            assert opened[name]["theme"] == settings["theme"], f"the {name} page uses another theme"
        assert all(opened["alarms"]["alarmSettings"].values()), "the site's page does not raise every alarm"
        assert not any(opened["paint"]["alarmSettings"].values()), "the paint page still raises alarms"

        for mgdl in readings:
            await sweep.delete_readings()
            browser("cleared")

            browser("mark")
            now = datetime.now(timezone.utc)
            sweep.write_reading(mgdl, now)
            page = browser("observe", text=None)
            for name in ("alarms", "paint"):
                assert page[name]["latest"] == mgdl, f"the {name} page shows {page[name]['latest']}, not {mgdl}"

            await coordinator.async_refresh()
            await hass.async_block_till_done()
            glucose = hass.states.get("sensor.parity_glucose")
            last = hass.states.get("sensor.parity_last_reading")
            assert glucose is not None and last is not None, "card requires the glucose and timestamp entities"
            assert float(glucose.attributes["native_mgdl"]) == mgdl, f"Home Assistant read another reading: {glucose}"
            card = browser("card", states={"sensor.parity_glucose": glucose.as_dict(),
                                           "sensor.parity_last_reading": last.as_dict()})
            assert card["hour"] not in range(0, 7) and card["hour"] < 21, "card rendered in night mode"
            # With limit_text the card prints the page's own LOW / HIGH: its text must be the page's, always.
            limits = browser("card", states={"sensor.parity_glucose": glucose.as_dict(),
                                             "sensor.parity_last_reading": last.as_dict()},
                             config={"limit_text": True})

            shown = page["paint"]
            # The page prints LOW from 39 up to 40 and HIGH above 400 (updateCurrentSGV). The numeric outputs (the
            # glucose sensor, the card by default) carry the number there (E-1d, at every such reading); the page's
            # text is the glucose alarm sensor's page_text.
            if 39 <= mgdl < 40 or mgdl > 400:
                label = "LOW" if mgdl < 40 else "HIGH"
                if shown["text"] != label:
                    mismatches.append({"mgdl": mgdl, "what": "stock label", "page": shown["text"], "expected": label})
                if "E-1d" not in approved:
                    mismatches.append({"mgdl": mgdl, "what": "numeric presentation", "needs_owner_approval": "E-1d"})
                elif card["text"] == numeric[mgdl]:
                    note_exception("E-1d", {"mgdl": mgdl, "nightscout": shown["text"], "current": card["text"]})
                else:
                    mismatches.append({"mgdl": mgdl, "what": "text", "nightscout": numeric[mgdl], "card": card["text"]})
                expected_page_text = shown["text"]
            else:
                if card["text"] != shown["text"]:
                    mismatches.append({"mgdl": mgdl, "what": "text", "page": shown["text"], "card": card["text"]})
                expected_page_text = None
            alarm_entity = hass.states.get("sensor.parity_glucose_alarm")
            if alarm_entity is None or alarm_entity.attributes.get("page_text") != expected_page_text:
                mismatches.append({"mgdl": mgdl, "what": "alarm page_text", "page": shown["text"],
                                   "entity": alarm_entity and alarm_entity.attributes.get("page_text")})

            if limits["text"] != shown["text"]:
                mismatches.append({"mgdl": mgdl, "what": "limit_text text", "page": shown["text"],
                                   "card": limits["text"]})
            # The glucose sensor's own state is the served number in every case (in the site's unit), for graphs and
            # statistics: on mg/dL sites exactly the reading written, 39.9 included.
            try:
                numeric_state = math.isfinite(float(glucose.state))
            except ValueError:
                numeric_state = False
            if not numeric_state or (settings["units"] != "mmol" and float(glucose.state) != mgdl):
                mismatches.append({"mgdl": mgdl, "what": "glucose state", "state": glucose.state})

            for mode, rendered in (("default", card), ("limit_text", limits)):
                if rendered["paint"] != shown["paint"]:
                    mismatches.append({"mgdl": mgdl, "what": f"{mode} colours", "page": shown["paint"],
                                       "card": rendered["paint"], "page_classes": shown["classes"]})
                if rendered["alarm"] != card["alarm"]:
                    mismatches.append({"mgdl": mgdl, "what": f"{mode} alarm", "card": rendered["alarm"]})
            seen["paint"].add(json.dumps(shown["paint"], sort_keys=True))

            page_alarm = _page_alarm(page["alarms"])
            card_alarm = CARD_ALARMS.get(card["alarm"]) if card["alarm"] else None
            if card["alarm"] and card_alarm is None:
                mismatches.append({"mgdl": mgdl, "what": "unknown card alarm", "card": card["alarm"]})
            elif page_alarm != card_alarm:
                mismatches.append({"mgdl": mgdl, "what": "alarm", "page": page_alarm, "card": card["alarm"],
                                   "page_events": page["alarms"]["alarms"]})
            entity = hass.states.get("sensor.parity_glucose_alarm")
            if entity is None or entity.state != ENTITY_ALARMS.get(page_alarm):
                mismatches.append({"mgdl": mgdl, "what": "glucose alarm entity", "page": page_alarm,
                                   "entity": entity and entity.state})
            seen["alarms"].add(page_alarm)
    finally:
        browser.close()
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    alarms = sorted(map(str, seen["alarms"]))
    print(f"{sweep.configured} on {_version()}: served {thresholds}, theme {settings['theme']}; "
          f"{len(readings)} readings; page colours {len(seen['paint'])}, page alarms {alarms}")
    assert not mismatches, report(mismatches)
    # A sweep crossing every served threshold must see simplealarms alone raise both levels on both sides. AR2
    # alarms by its forecast's distance from 120 mg/dL, not by the thresholds, and wins a tie of levels (it comes
    # first), so where it runs the page must raise both levels, sides as AR2's forecast has them.
    raised = set(filter(None, seen["alarms"]))
    if not sweep.configured.endswith(":simple"):
        assert {level for level, _ in raised} == {"urgent", "warning"}, f"the page did not raise both levels: {raised}"
    else:
        assert {("urgent", "LOW"), ("warning", "LOW"), ("warning", "HIGH"), ("urgent", "HIGH")} <= raised, (
            f"the sweep did not reach every alarm on the page: {seen['alarms']}")
