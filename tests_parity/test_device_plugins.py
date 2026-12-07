"""Device plugins against stock Nightscout: cannula, sensor, insulin and pump battery ages, the uploader battery, the
pump and the closed loop (#19).

A second stock server of the release under test runs with those plugins enabled (tests_parity/stock.sh `devices:`
profile), with each plugin's own defaults or with every limit and display option changed. For each scenario below
its treatments and device statuses are written to that server, and once the server holds them:

* Home Assistant refreshes from it, and every device entity must carry exactly the value, text and level the
  server's plugin computed (/api/v2/properties, read straight after), or no value where the server served none;
* a fresh stock page is opened on the same server, and the text each plugin's pill shows, computed by the page
  itself in the browser, must equal the entity's `site_display`, with the pill's level class matching the
  entity's level.

Nothing here knows a plugin rule: expected values are what the server serves and what its own page shows. Times are
set half an hour off each whole hour so no age can tick over between Home Assistant's read and the test's.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import time
from urllib.parse import urlencode

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.const import CONF_USE_API_SECRET, DOMAIN

from .conftest import ROOT, SLOT, STATE_DIR, report
from .stock_site import Browser, SecondSite, second_site
from .test_rendered_page import _daytime_zone

CARD = ROOT / "custom_components" / "nightscout_extended" / "www" / "nightscout-glucose-card.js"

DEVICE = "device-plugins"
# Five slots up, as the threshold sweep; the two never run at once (each test stops its server).
DEVICES_SLOT = SLOT + 5
PLUGINS = ("cage", "sage", "iage", "bage", "upbat", "pump", "openaps", "loop")
VARIANTS = {"mgdl-default": ["devices:default"], "mgdl-custom": ["devices:tuned"], "mmol-custom": ["devices:tuned"]}
# lib/levels.js level2Display, lower-cased, as the entities name the served levels.
LEVELS = {2: "urgent", 1: "warning", 0: "info", -1: "low", -2: "lowest", -3: "none"}


def _profile() -> str:
    return (STATE_DIR / "profile").read_text()


def _version() -> str:
    return (STATE_DIR / "version").read_text().strip()


def _variants():
    try:
        return VARIANTS[_profile()]
    except (FileNotFoundError, KeyError):
        return []


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _scenarios(now: datetime) -> list[dict]:
    """Treatments as (eventType, hours before now, notes[, fields]) and device statuses as (minutes before now,
    body)."""
    def ago(minutes: float) -> str:
        return _iso(now - timedelta(minutes=minutes))

    return [
        {"name": "nothing recorded", "treatments": [], "statuses": []},
        {
            "name": "ages, pump, uploader and both loops",
            "treatments": [
                ("Site Change", 80.5, None), ("Site Change", 50.5, "left arm"), ("Site Change", -2.5, "future"),
                ("Sensor Start", 150.5, None), ("Sensor Change", 3.5, "new sensor"),
                ("Insulin Change", 1.5, "new vial"), ("Pump Battery Change", 330.5, None),
                # The rig reports IOB itself, so the iob plugin shows the rig's, not this bolus.
                ("Meal Bolus", 0.75, None, {"insulin": 2, "carbs": 30}),
            ],
            "statuses": [
                (2, {"device": "openaps://rig",
                     "pump": {"clock": ago(2), "reservoir": 7.5, "battery": {"percent": 25},
                              "status": {"status": "normal", "bolusing": False, "suspended": False,
                                         "timestamp": ago(2)}},
                     "uploader": {"battery": 45},
                     "openaps": {"suggested": {"timestamp": ago(2), "bg": 120, "eventualBG": 130},
                                 "enacted": {"timestamp": ago(2), "received": True, "rate": 0.5, "duration": 30},
                                 "iob": {"timestamp": ago(2), "iob": 1.2}}}),
                (3, {"device": "loop://iphone", "uploader": {"battery": 80},
                     "loop": {"timestamp": ago(3), "name": "Loop",
                              "enacted": {"timestamp": ago(3), "received": True, "rate": 1, "duration": 30}}}),
            ],
        },
        {
            "name": "restarted sensor, empty reservoir, volts, suspended pump, failed loops",
            "treatments": [
                ("Sensor Change", 30.5, None), ("Sensor Start", 0.5, "restart"), ("Site Change", 24.5, None),
                ("Insulin Change", 23.5, None), ("Pump Battery Change", 0.5, None),
                # No device has reported IOB within the iob plugin's window, so this bolus counts (Care Portal).
                ("Correction Bolus", 0.25, None, {"insulin": 1.5}), ("Carb Correction", 1.25, None, {"carbs": 12}),
                ("Temp Basal", 0.5, None, {"absolute": 0.3, "duration": 60}),
            ],
            "statuses": [
                (25, {"device": "openaps://rig",
                      "pump": {"clock": ago(25), "reservoir": 0, "battery": {"voltage": 1.38},
                               "status": {"status": "normal", "suspended": True, "timestamp": ago(25)}},
                      "uploader": {"batteryVoltage": 3950},
                      "openaps": {"enacted": {"timestamp": ago(25), "received": False, "rate": 0, "duration": 30},
                                  "iob": {"timestamp": ago(25), "iob": 0}}}),
                (4, {"device": "loop://iphone", "loop": {"timestamp": ago(4), "failureReason": "pump comms"}}),
            ],
        },
        {
            "name": "patch pump without reservoir reading, charging uploader, loop recommendation",
            "treatments": [("Site Change", 71.5, None), ("Sensor Change", 167.5, None),
                           ("Meal Bolus", 2.75, None, {"insulin": 4, "carbs": 45})],
            "statuses": [
                (1, {"device": "xdrip://phone", "isCharging": True, "uploader": {"battery": 100},
                     "pump": {"clock": ago(1), "manufacturer": "Insulet", "model": "Eros", "battery": {"percent": 100},
                              "status": {"status": "normal", "bolusing": True, "timestamp": ago(1)}}}),
                (2, {"device": "loop://iphone",
                     "loop": {"timestamp": ago(2), "recommendedTempBasal": {"timestamp": ago(2), "rate": 0.2},
                              "iob": {"timestamp": ago(2), "iob": 0.83}, "cob": {"timestamp": ago(2), "cob": 17.4}}}),
            ],
        },
    ]


# Where the server's own data holds each change type (lib/data/dataloader.js), and so where each age plugin reads it.
TYPED = {"Site Change": "sitechangeTreatments", "Sensor Start": "sensorTreatments",
         "Sensor Change": "sensorTreatments", "Insulin Change": "insulinchangeTreatments",
         "Pump Battery Change": "batteryTreatments"}


class DeviceSite:
    """Writes and clears the scenarios on the devices server and waits until its own data holds them."""

    def __init__(self, site: SecondSite) -> None:
        self.site = site
        self.round = 0

    def _data(self) -> dict:
        return self.site.request("GET", "/api/v2/ddata/at/")

    async def _until(self, done, what: str) -> None:
        deadline = time.monotonic() + 60
        while not done(self._data()):
            if time.monotonic() > deadline:
                raise RuntimeError(f"the devices server did not {what}")
            await asyncio.sleep(0.3)

    async def _served(self, done, what: str) -> None:
        """Wait until the plugin properties the server serves reflect the data.

        /api/v2/ddata/at/ loads afresh from the database, but /api/v2/properties computes from the data the server
        holds in memory, which it reloads a moment after a write or delete (lib/server/bootevent.js)."""
        deadline = time.monotonic() + 60
        while not done(self.site.request("GET", "/api/v2/properties/" + ",".join(PLUGINS))):
            if time.monotonic() > deadline:
                raise RuntimeError(f"the devices server did not serve {what}")
            await asyncio.sleep(0.3)

    async def clear(self) -> None:
        since = {"find[created_at][$gte]": "2000-01-01T00:00:00.000Z"}
        self.site.request("DELETE", "/api/v1/treatments/?" + urlencode(since))
        self.site.request("DELETE", "/api/v1/devicestatus/?" + urlencode(since))
        lists = ("treatments", "devicestatus", *TYPED.values())
        await self._until(lambda data: not any(data.get(name) for name in lists), "drop the previous scenario")
        await self._served(lambda props: _serves(props, {}, {}), "the cleared data")

    async def write(self, scenario: dict, now: datetime) -> None:
        treatments = [{"eventType": kind, "created_at": _iso(now - timedelta(hours=hours)), "enteredBy": DEVICE,
                       **({"notes": notes} if notes else {}), **(extra[0] if extra else {})}
                      for kind, hours, notes, *extra in scenario["treatments"]]
        # Each round's devices have names of their own, so nothing served for an earlier round can pass for it.
        self.round += 1
        statuses = [{"created_at": _iso(now - timedelta(minutes=minutes)), **body,
                     "device": f"{body['device']}-{self.round}"} for minutes, body in scenario["statuses"]]
        if treatments:
            self.site.request("POST", "/api/v1/treatments", treatments)
        for status in statuses:
            self.site.request("POST", "/api/v1/devicestatus", status)
        newest: dict[str, str] = {}
        for row in treatments:
            if row["created_at"] <= _iso(now):
                newest[row["eventType"]] = max(newest.get(row["eventType"], ""), row["created_at"])

        def loaded(data: dict) -> bool:
            # The server loads each change type into a list of its own over a window of its own
            # (lib/data/dataloader.js), so older changes may stay out of it; wait for the newest of each type. A
            # release without that list has no plugin reading it.
            for kind, created in newest.items():
                held = data.get(TYPED.get(kind, "treatments"))
                if held is not None and created not in {item.get("created_at") for item in held}:
                    return False
            return len(data.get("devicestatus") or []) == len(statuses)

        await self._until(loaded, f"load scenario {scenario['name']!r}")
        await self._served(lambda props: _serves(props, newest, statuses), f"scenario {scenario['name']!r}")


def _ms(created: str) -> int:
    return int(datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp() * 1000)


def _serves(props: dict, newest: dict[str, str], statuses: list[dict]) -> bool:
    """Whether the served properties come from these treatments (the newest of each type) and device statuses."""
    def dated(kind):
        return _ms(newest[kind]) if kind in newest else None

    for plugin, kind in (("cage", "Site Change"), ("iage", "Insulin Change"), ("bage", "Pump Battery Change")):
        if plugin in props and props[plugin].get("treatmentDate") != dated(kind):
            return False
    if "sage" in props:
        for kind in ("Sensor Start", "Sensor Change"):
            if (props["sage"].get(kind) or {}).get("treatmentDate") != dated(kind):
                return False
    devices = {kind: {status["device"] for status in statuses if kind in status}
               for kind in ("uploader", "openaps", "loop", "pump")}
    if "upbat" in props and set((props["upbat"].get("devices") or {})) != devices["uploader"]:
        return False
    if "openaps" in props and set((props["openaps"].get("seenDevices") or {})) != devices["openaps"]:
        return False
    if "pump" in props and props["pump"].get("device") not in (devices["pump"] or {None}):
        return False
    loops = sorted(status["loop"]["timestamp"] for status in statuses if "loop" in status)
    last = (props.get("loop") or {}).get("lastLoop") or {}
    return "loop" not in props or last.get("timestamp") == (loops[-1] if loops else None)


def _served_time(value) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, tz=UTC).isoformat()
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).isoformat()
    return None


def _expected(props: dict) -> dict[str, tuple]:
    """Each device entity's (value, attributes) as the served plugin properties give them, else absent."""
    out: dict[str, tuple] = {}

    def age(info: dict, **extra):
        found = info.get("found") is True
        return (info.get("age") if found else None, {
            "changed_at": _served_time(info.get("treatmentDate")) if found else None,
            "site_display": info.get("display"),
            "level": LEVELS.get(info.get("level")),
            "notes": info.get("notes") if found else None,
            **extra,
        })

    for key, plugin in (("cannula_age", "cage"), ("insulin_age", "iage"), ("pump_battery_age", "bage")):
        if plugin in props:
            out[key] = age(props[plugin])
    if "sage" in props:
        chosen = props["sage"]["min"]
        out["sensor_age"] = age(props["sage"][chosen], event=chosen)
    if "upbat" in props:
        upbat = props["upbat"]
        lowest = upbat.get("min") or {}
        out["uploader_battery"] = (lowest.get("battery"), {
            "site_display": upbat.get("display"), "voltage": lowest.get("voltage"),
            "level": upbat.get("level"), "status": upbat.get("status")})
    if "pump" in props:
        data = props["pump"]["data"]
        reservoir, battery = data.get("reservoir") or {}, data.get("battery") or {}
        status, clock = data.get("status") or {}, data.get("clock") or {}
        out["pump_reservoir"] = (reservoir.get("value"), {
            "site_display": reservoir.get("display"), "level": LEVELS.get(reservoir.get("level"))})
        out["pump_battery"] = (battery.get("value") if battery.get("unit") == "percent" else None, {
            "site_display": battery.get("display"),
            "voltage": battery.get("value") if battery.get("unit") == "volts" else None,
            "level": LEVELS.get(battery.get("level"))})
        out["pump_status"] = (status.get("value"), {
            "pump_clock": _served_time(clock.get("value")), "clock_display": clock.get("display"),
            "level": LEVELS.get(data.get("level")), "title": data.get("title"),
            "manufacturer": data.get("manufacturer"), "model": data.get("model")})
    if "openaps" in props:
        status = props["openaps"]["status"]
        out["openaps_status"] = (status["code"], {"symbol": status["symbol"], "label": status["label"],
                                                  "last_loop": _served_time(props["openaps"].get("lastLoopMoment"))})
    if "loop" in props:
        display, last = props["loop"]["display"], props["loop"].get("lastLoop") or {}
        out["loop_status"] = (display["code"], {"symbol": display["symbol"], "label": display["label"],
                                                "last_loop": _served_time(last.get("timestamp"))})
    return out


def _as_state(served) -> object:
    """A served value as a Home Assistant state holds it: floats keep 15 significant digits in the state text."""
    if isinstance(served, float):
        return float(f"{served:.15g}")
    return served


def _state_value(state) -> object:
    if state.state in ("unknown", "unavailable"):
        return None
    try:
        number = float(state.state)
    except ValueError:
        return state.state
    return number


ALWAYS_SERVED = ("openaps_status", "loop_status", "insulin_on_board", "carbs_on_board", "current_basal")
# The pill classes the page gives each level (cannulaage.js and the other ages; levels.toStatusClass for the pump).
AGE_CLASS = {"urgent": "urgent", "warning": "warn"}
PUMP_CLASS = {"urgent": "urgent", "warning": "warn"}


@pytest.fixture(params=_variants() or [pytest.param(None, marks=pytest.mark.skip(
    reason="the device plugins run on the suite's site profiles"))])
def devices(request, tmp_path):
    with second_site(request.param, _version(), tmp_path / "devices-state", DEVICES_SLOT, DEVICE) as site:
        yield site


async def test_device_entities_match_the_server_and_its_page(hass: HomeAssistant, devices: SecondSite):
    status = devices.request("GET", "/api/v1/status.json")
    assert status["version"] == _version(), "the devices server runs a different release"
    enable = status["settings"]["enable"]
    assert set(PLUGINS) <= set(enable), f"the devices server does not run every device plugin: {enable}"
    # The pump pill's fields as the page reads them (pump.js getPrefs: PUMP_FIELDS, lower-cased, else reservoir).
    fields = ((status.get("extendedSettings") or {}).get("pump", {}).get("fields") or "reservoir").lower().split(" ")

    entry = MockConfigEntry(domain=DOMAIN, unique_id=devices.url, title="Parity",
                            data={CONF_URL: devices.url, CONF_API_KEY: devices.secret, CONF_USE_API_SECRET: True})
    entry.add_to_hass(hass)
    # The basal sensor is disabled by default; register it enabled first, to compare it too.
    er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{devices.url}_basal", config_entry=entry,
                                           suggested_object_id="parity_current_basal")
    assert await hass.config_entries.async_setup(entry.entry_id), "integration failed to set up against stock"
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    site = DeviceSite(devices)
    browser = Browser()
    browser("cardpage", card=str(CARD), timezone=_daytime_zone(datetime.now(UTC)))
    mismatches: list[dict] = []
    seen: dict[str, set] = {}
    try:
        for scenario in _scenarios(datetime.now(UTC)):
            await site.clear()
            now = datetime.now(UTC)
            scenario = next(s for s in _scenarios(now) if s["name"] == scenario["name"])
            await site.write(scenario, now)

            served_path = "/api/v2/properties/" + ",".join((*PLUGINS, "iob", "cob", "basal"))
            before = devices.request("GET", served_path)
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            assert coordinator.last_update_success, f"refresh failed: {coordinator.last_exception!r}"
            props = devices.request("GET", served_path)
            expected = _expected(props)
            # Treatment plugins too: IOB and its source (a device's own IOB, else the treatments'), COB, basal.
            data = coordinator.data

            def treatment_values(served):
                return {"insulin_on_board": (served.get("iob") or {}).get("iob"),
                        "carbs_on_board": (served.get("cob") or {}).get("cob"),
                        "current_basal": ((served.get("basal") or {}).get("current") or {}).get("totalbasal")}

            first, last = treatment_values(before), treatment_values(props)
            for key, read in (("insulin_on_board", data.iob), ("carbs_on_board", data.cob),
                              ("current_basal", data.basal)):
                state = hass.states.get(f"sensor.parity_{key}")
                # Releases that compute properties per request (14.1.0) decay IOB and COB between reads, so Home
                # Assistant's read must lie between the stock reads just before and just after it; where the
                # server serves the same both times, it must be exactly that.
                low, high = sorted((first[key], last[key]), key=lambda v: (v is not None, v or 0))
                exact = first[key] == last[key]
                within = read == low if exact else (
                    None not in (low, high, read) and low <= read <= high)
                if not within or state is None or _state_value(state) != _as_state(read):
                    mismatches.append({"scenario": scenario["name"], "entity": key, "what": "value",
                                       "served_before": first[key], "served_after": last[key], "read": read,
                                       "entity_state": state and state.state})
                seen.setdefault(key, set()).add(str(read))
            iob_state = hass.states.get("sensor.parity_insulin_on_board")
            if iob_state.attributes.get("source") != (props.get("iob") or {}).get("source"):
                mismatches.append({"scenario": scenario["name"], "entity": "insulin_on_board", "what": "source",
                                   "served": props["iob"].get("source"), "entity_attribute": iob_state.attributes})
            for key in ("cannula_age", "sensor_age", "insulin_age", "pump_battery_age", "uploader_battery",
                        "pump_reservoir", "pump_battery", "pump_status", "openaps_status", "loop_status"):
                state = hass.states.get(f"sensor.parity_{key}")
                if state is None:
                    mismatches.append({"scenario": scenario["name"], "entity": key, "what": "missing entity"})
                    continue
                value, attrs = expected.get(key, (None, None))
                if _state_value(state) != _as_state(value):
                    mismatches.append({"scenario": scenario["name"], "entity": key, "what": "value",
                                       "served": value, "entity_state": state.state})
                for name, served in (attrs or {}).items():
                    if state.attributes.get(name) != served:
                        mismatches.append({"scenario": scenario["name"], "entity": key, "what": name,
                                           "served": served, "entity_attribute": state.attributes.get(name)})
                seen.setdefault(key, set()).add(str(value))

            # The page computes the same plugins itself, in the browser, from the data the server sends it.
            named = (*PLUGINS, "iob")
            pills = browser("pills", base=devices.url, expect=["cage", "sage", "iage", "bage", "pump", "iob"])["pills"]
            shown = {next(c for c in pill["classes"] if c in named): pill
                     for pill in pills if any(c in named for c in pill["classes"])}
            # cob.js passes the sandbox, not itself, to updatePillText, so its pill's class is the sandbox's
            # (undefined) name; it is the pill labelled COB.
            cob_pills = [pill for pill in pills if pill["label"] == "COB"]
            if len(cob_pills) == 1:
                shown["cob"] = cob_pills[0]

            def entity(key):
                return hass.states.get(f"sensor.parity_{key}")

            def check(plugin, what, page, ours):
                if page != ours:
                    mismatches.append({"scenario": scenario["name"], "pill": plugin, "what": what,
                                       "page": page, "entity": ours})

            for plugin, key in (("cage", "cannula_age"), ("sage", "sensor_age"), ("iage", "insulin_age"),
                                ("bage", "pump_battery_age")):
                pill, attrs = shown.get(plugin), entity(key).attributes
                if pill is None:
                    check(plugin, "pill", None, attrs.get("site_display"))
                    continue
                check(plugin, "text", pill["value"], attrs.get("site_display"))
                level_class = AGE_CLASS.get(attrs.get("level"))
                check(plugin, "level", {"urgent", "warn"} & set(pill["classes"]), {level_class} - {None})

            pump = shown.get("pump")
            reservoir, battery, pump_status = (entity("pump_reservoir").attributes, entity("pump_battery").attributes,
                                               entity("pump_status"))
            displays = {"reservoir": reservoir.get("site_display"), "battery": battery.get("site_display"),
                        "clock": pump_status.attributes.get("clock_display"),
                        "status": pump_status.state if pump_status.state != "unknown" else None}
            # pump.js updateVisualisation: the selected fields' texts, in its own field order.
            text = " ".join(displays[name] for name in ("reservoir", "battery", "clock", "status")
                            if name in fields and displays[name] is not None)
            check("pump", "text", pump and pump["value"], text if pump else None)
            if pump:
                level_class = PUMP_CLASS.get(pump_status.attributes.get("level"), "current")
                check("pump", "level", {"urgent", "warn", "current"} & set(pump["classes"]), {level_class})

            upbat, uploader = shown.get("upbat"), entity("uploader_battery").attributes
            if upbat is not None and "hidden" not in upbat["classes"]:
                check("upbat", "text", upbat["value"], uploader.get("site_display"))
                check("upbat", "level", {"urgent", "warn", "current"} & set(upbat["classes"]),
                      {uploader.get("status")} - {None})
            for plugin, key, name in (("openaps", "openaps_status", "OpenAPS"), ("loop", "loop_status", "Loop")):
                pill, ours = shown.get(plugin), entity(key)
                if pill is not None and ours.state != "unknown":
                    last = (props.get("loop") or {}).get("lastLoop") or {} if plugin == "loop" else {}
                    loop_name = last.get("name")
                    check(plugin, "label", pill["label"], f"{loop_name or name} {ours.attributes.get('symbol')}")

            # The card's IOB and COB, rendered from the same states, against the page's own pills.
            states = {f"sensor.parity_{key}": hass.states.get(f"sensor.parity_{key}").as_dict()
                      for key in ("glucose", "last_reading", "insulin_on_board", "carbs_on_board")}
            footer = browser("card", states=states, config={"show_footer": True})["footer"]
            for plugin, prefix, unit in (("iob", "IOB ", " U"), ("cob", "COB ", " g")):
                ours = next((part for part in footer if part.startswith(prefix)), None)
                page = shown[plugin]["value"] if plugin in shown else None
                if page in ("---U", "---g") or page is None:
                    check(plugin, "card", None, ours)
                else:
                    check(plugin, "card", page[:-1], ours and ours.removeprefix(prefix).removesuffix(unit))
    finally:
        browser.close()
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    print(f"{devices.configured} on {_version()}: values seen {dict((k, sorted(v)) for k, v in seen.items())}")
    assert not mismatches, report(mismatches)
    # The scenarios must reach several values of each entity, and no value where the server serves none, or the
    # comparison proved nothing. The loop plugins always serve a status ("warning" with no loop data), and the
    # treatment plugins a number (0 with no treatments).
    for key, values in seen.items():
        assert len(values) >= 2, f"{key} saw only {sorted(values)}"
        assert key in ALWAYS_SERVED or "None" in values, f"{key} never had no value: {values}"
