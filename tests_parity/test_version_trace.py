"""Run-time checks of documented behaviour differences between stock releases (docs/parity/nightscout-versions.md).

Each check seeds the running server, measures what it serves, and asserts what that release's code does. The
integration must then show exactly what the server it is connected to served, whichever release that is.

D-14  Deleted records (isValid: false): 14.2.6 returns them from v1 reads and counts them in IOB and COB;
      15.0.9 leaves them out unless the read names isValid.
D-20  An SGV stored without sysTime or created_at: 15.0.9 dates it by `date` and uses it as the current
      reading; 14.2.6's data loader drops it, so bgnow stays on the previous reading.

The assertions do not depend on IOB curve shape or profile values: the only valid insulin seeded is 1.00 U and
no valid carbs are seeded, so IOB above 1.00 U or any COB can only come from the deleted records.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL, STATE_UNKNOWN, UnitOfBloodGlucoseConcentration
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_conversion import BloodGlucoseConcentrationConverter
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.api import NightscoutClient
from custom_components.nightscout_extended.const import CONF_USE_API_SECRET, DOMAIN

from .conftest import BASE_URL
from .stock_contract import StockContract
from .version_stock import (
    STOCK_VERSION, await_stock, iso, millis, named_read_subject, parked_collections, read_subject, request, require,
    seeded_collections,
)
from .release_expectations import expectation_for

MGDL = UnitOfBloodGlucoseConcentration.MILLIGRAMS_PER_DECILITER
MMOL = UnitOfBloodGlucoseConcentration.MILLIMOLE_PER_LITER
ENTERED_BY = "version-trace"
VALID_INSULIN_U = 1.0
# What each release's code does with this seed (docs/parity/nightscout-versions.md, D-14 and D-20).
EXPECTED = {
    "15.0.9": {"deleted_in_v1": False, "deleted_in_iob_cob": False, "dateless_sgv_is_current": True},
    "14.2.6": {"deleted_in_v1": True, "deleted_in_iob_cob": True, "dateless_sgv_is_current": False},
}


# Which change decides each expectation (docs/parity/nightscout-versions.md).
CHANGES = {"deleted_in_v1": "D-14", "deleted_in_iob_cob": "D-14", "dateless_sgv_is_current": "D-20"}
_RELEASE_EXPECTED: dict[str, bool] = {}


@pytest.fixture(scope="module", autouse=True)
def _release_expected(native_lib):
    """What the connected release's own code does with the seed (release_expectations.py)."""
    _RELEASE_EXPECTED.clear()
    _RELEASE_EXPECTED.update(expectation_for(STOCK_VERSION, EXPECTED, CHANGES, native_lib))
    yield


def _expected() -> dict[str, bool]:
    require(bool(_RELEASE_EXPECTED), "the release's expectation was not derived")
    return _RELEASE_EXPECTED


def _oid() -> str:
    return uuid4().hex[:24]


def _world(now: datetime) -> dict[str, list[dict]]:
    def entry(when: datetime, sgv: int, *, sys_time: bool) -> dict:
        row = {"_id": _oid(), "type": "sgv", "date": millis(when), "dateString": iso(when), "sgv": sgv,
               "direction": "Flat", "device": "version-trace-cgm"}
        if sys_time:  # as the v1 entries API stores an upload
            row.update(sysTime=iso(when), utcOffset=0)
        return row

    def treatment(when: datetime, event: str, *, deleted: bool, **values: object) -> dict:
        row = {"_id": _oid(), "created_at": iso(when), "date": millis(when), "eventType": event,
               "enteredBy": ENTERED_BY, "notes": f"{event} ({'deleted' if deleted else 'valid'})", **values}
        if deleted:
            row["isValid"] = False
        return row

    profile_at = now - timedelta(days=1)
    schedule = {"basal": 0.8, "sens": 50, "carbratio": 10, "target_low": 90, "target_high": 110}
    profile = {
        "_id": _oid(), "date": millis(profile_at), "created_at": iso(profile_at), "startDate": iso(profile_at),
        "defaultProfile": "Trace", "units": "mg/dl",
        "store": {"Trace": {"dia": 3, "carbs_hr": 20, "units": "mg/dl", "timezone": "Etc/UTC",
                            **{key: [{"time": "00:00", "value": value, "timeAsSeconds": 0}]
                               for key, value in schedule.items()}}},
    }
    return {
        "entries": [
            entry(now - timedelta(minutes=10), 120, sys_time=True),
            entry(now - timedelta(minutes=5), 125, sys_time=True),
            entry(now, 131, sys_time=False),
        ],
        "treatments": [
            treatment(now - timedelta(minutes=40), "Correction Bolus", deleted=False, insulin=VALID_INSULIN_U),
            treatment(now - timedelta(minutes=20), "Correction Bolus", deleted=True, insulin=2.0),
            treatment(now - timedelta(minutes=15), "Carb Correction", deleted=True, carbs=20),
        ],
        "profile": [profile],
    }


@pytest.fixture(scope="module")
def trace(stock, native_lib):
    contract = StockContract.from_stock_lib(native_lib)
    status, _, body = request("/swagger.json")
    require(status == 200, "published v1 Swagger was unavailable")
    contract.verify_served_v1(body)
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    world = _world(now)
    with (parked_collections(stock, ("treatments", "devicestatus", "profile")),
          seeded_collections(stock, world, []), named_read_subject(stock) as name):
        reader = read_subject(stock, name, contract)

        def loaded():
            props = request("/api/v2/properties/bgnow", headers=reader.headers)[2]
            return isinstance(props, dict) and (props.get("bgnow") or {}).get("last") is not None

        await_stock(loaded, "a current reading")
        yield world, reader


def _v1_treatments(reader, **find: str) -> list[dict]:
    params = {"find[enteredBy]": ENTERED_BY, **{f"find[{key}]": value for key, value in find.items()}}
    status, _, rows = request("/api/v1/treatments.json", headers=reader.headers, params=params)
    assert status == 200 and isinstance(rows, list)
    return rows


def _props(reader) -> dict:
    status, _, props = request("/api/v2/properties/bgnow,iob,cob", headers=reader.headers)
    assert status == 200 and isinstance(props, dict)
    return props


def test_deleted_treatments_in_v1_reads(trace):
    """D-14: a v1 read without isValid returns deleted treatments on 14.2.6 only."""
    world, reader = trace
    valid = {row["_id"] for row in world["treatments"] if "isValid" not in row}
    deleted = {row["_id"] for row in world["treatments"] if row.get("isValid") is False}
    served = {row["_id"] for row in _v1_treatments(reader)}
    assert served == (valid | deleted if _expected()["deleted_in_v1"] else valid)


def test_deleted_treatments_in_iob_and_cob(trace):
    """D-14: 14.2.6 counts the deleted 2.00 U bolus and 20 g carbs; 15.0.9 counts neither."""
    world, reader = trace
    props = _props(reader)
    iob, cob = props["iob"], props["cob"]
    valid_bolus, deleted_bolus, deleted_carbs = world["treatments"]
    assert iob["source"] == cob["source"] == "Care Portal"
    assert type(iob.get("iob")) in (int, float) and type(cob.get("cob")) in (int, float), (
        f"the server did not calculate IOB/COB from the seeded profile: iob={iob.get('iob')!r} cob={cob.get('cob')!r}"
    )
    if _expected()["deleted_in_iob_cob"]:
        assert iob["iob"] > VALID_INSULIN_U, f"IOB {iob['iob']} U does not include the deleted bolus"
        assert iob["lastBolus"]["_id"] == deleted_bolus["_id"]
        assert cob["cob"] > 0, "COB does not include the deleted carbs"
        assert cob["lastCarbs"]["_id"] == deleted_carbs["_id"]
    else:
        assert 0 < iob["iob"] <= VALID_INSULIN_U, f"IOB {iob['iob']} U includes more than the valid bolus"
        assert iob["lastBolus"]["_id"] == valid_bolus["_id"]
        assert cob["cob"] == 0
        assert cob["lastCarbs"] is None


def _newest_sgv(reader, params: dict[str, str], world) -> str:
    status, _, rows = request("/api/v1/entries/sgv.json", headers=reader.headers, params=params)
    assert status == 200 and isinstance(rows, list) and rows, f"v1 {params} returned {rows!r}"
    seeded = [(row["_id"], row["sgv"], row["date"]) for row in world["entries"]]
    served = [(row.get("_id"), row.get("sgv"), row.get("date"), row.get("sysTime")) for row in rows]
    print(f"v1 {params}: served {served}; seeded {seeded}")
    return rows[0]["_id"]


def test_sgv_without_sys_time(trace):
    """D-20: only 15.0.9 uses the SGV stored without sysTime as the current reading.

    A v1 read with a find goes to MongoDB and returns it on both. A v1 read with no find and a count no larger
    than the server's cache is answered from that cache (lib/api/entries/index.js: 14.2.6 :441-485, 15.0.9
    :467-514), so on 14.2.6 it skips the entry there too.
    """
    world, reader = trace
    previous, newest = world["entries"][1], world["entries"][2]
    from_storage = {"count": "1", "find[date][$gte]": str(world["entries"][0]["date"])}
    assert _newest_sgv(reader, from_storage, world) == newest["_id"]
    current = newest if _expected()["dateless_sgv_is_current"] else previous
    assert _newest_sgv(reader, {"count": "1"}, world) == current["_id"]
    bgnow = _props(reader)["bgnow"]
    assert (bgnow["last"], bgnow["mills"]) == (current["sgv"], current["date"])


@asynccontextmanager
async def _integration(hass, reader, monkeypatch):
    """Set up the integration against the seeded server and record every response it received."""
    received: dict[str, object] = {}
    original_get = NightscoutClient._get

    async def recording_get(client, path, query=None, **options):
        result = await original_get(client, path, query, **options)
        received[path] = result
        return result

    monkeypatch.setattr(NightscoutClient, "_get", recording_get)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=BASE_URL, title="Version Trace",
        data={CONF_URL: BASE_URL, CONF_API_KEY: reader.access,
              CONF_USE_API_SECRET: callable(getattr(NightscoutClient, "_select_v3", None))},
    )
    entry.add_to_hass(hass)
    try:
        require(await hass.config_entries.async_setup(entry.entry_id), "integration could not read stock")
        await hass.async_block_till_done()
        entities = {row.translation_key: row.entity_id
                    for row in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
                    if row.platform == DOMAIN}
        yield entities, received
    finally:
        if entry.state.name == "LOADED":
            require(await hass.config_entries.async_unload(entry.entry_id), "integration could not unload")
            await hass.async_block_till_done()


async def test_integration_shows_what_the_connected_server_served(hass, stock, trace, monkeypatch):
    """Whichever release it is connected to, the integration shows that server's reading, IOB, COB and last
    treatments, including D-14 and D-20 behaviour."""
    world, reader = trace
    valid_bolus, deleted_bolus, deleted_carbs = world["treatments"]
    expected = _expected()
    async with _integration(hass, reader, monkeypatch) as (entities, received):
        def state(key):
            value = hass.states.get(entities[key])
            assert value is not None, f"{key} has no state"
            return value

        props = next((value for path, value in received.items()
                      if path.startswith("/api/v2/properties/") and "iob" in path), None)
        assert isinstance(props, dict), "the integration did not read IOB and COB from properties"
        for key in ("iob", "cob"):
            served, shown = props[key].get(key), state(key).state
            if served is None:
                assert shown == STATE_UNKNOWN, f"server served no {key}; the integration shows {shown}"
            else:
                assert float(shown) == served
        bgnow = next(value["bgnow"] for path, value in received.items()
                     if path.startswith("/api/v2/properties/bgnow") and isinstance(value, dict))
        current = world["entries"][2] if expected["dateless_sgv_is_current"] else world["entries"][1]
        assert bgnow["last"] == current["sgv"]
        units = received["/api/v1/status.json"]["settings"]["units"]
        unit = MMOL if units.lower().startswith("mmol") else MGDL
        convert = BloodGlucoseConcentrationConverter.converter_factory(MGDL, unit)
        assert float(state("glucose").state) == pytest.approx(convert(current["sgv"]))

        rows = received["/api/v1/treatments.json"]
        assert isinstance(rows, list)
        ids = {row["_id"] for row in rows}
        assert valid_bolus["_id"] in ids
        assert ({deleted_bolus["_id"], deleted_carbs["_id"]} <= ids) is expected["deleted_in_v1"]
        assert not ({deleted_bolus["_id"], deleted_carbs["_id"]} & ids) or expected["deleted_in_v1"]
        for field, seeded_latest in (("insulin", deleted_bolus if expected["deleted_in_v1"] else valid_bolus),
                                     ("carbs", deleted_carbs if expected["deleted_in_v1"] else None)):
            latest = max((row for row in rows if row.get(field) and row["created_at"] <= iso(datetime.now(UTC))),
                         key=lambda row: row["created_at"], default=None)
            shown = state(f"last_{field}").state
            if latest is None:
                assert shown == STATE_UNKNOWN
            else:
                assert float(shown) == latest[field]
            if seeded_latest is not None:
                assert latest is not None and latest["_id"] == seeded_latest["_id"]
