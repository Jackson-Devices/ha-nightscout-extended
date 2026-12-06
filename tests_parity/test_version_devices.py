"""Run-time checks of how stock chooses device (loop/pump) IOB and COB, per release (D-18, D-19).

docs/parity/nightscout-versions.md documents these from the code; here each case is seeded into a stock server
and the served /api/v2/properties iob and cob are compared with what that release's code does:

  aaps_stale   AndroidAPS uploads openaps.suggested.COB without a timestamp. 14.2.6 dates such a block with
               moment(undefined), i.e. now (lib/plugins/cob.js fromDeviceStatus), so it is never stale. 15.0.9
               dates it by its record's created_at (lib/client-core/devicestatus/cob.js blockMills) and treats it
               as stale 10 minutes later (plugins/cob.js:41-43); with no carb treatments COB is then empty.
  aaps_fresh   the same upload 2 minutes old: both releases serve 25 g from OpenAPS (control).
  loop_no_profile  a Loop COB with no profile: 14.2.6 returns no COB at all without sens and carb ratio
               (plugins/cob.js:23-31); 15.0.9 serves the device COB (plugins/cob.js:35-52).
  iob_bad_time  two OpenAPS IOBs, the newer one with an unparseable timestamp (mills NaN). 14.2.6 sorts with
               _.sortBy, which puts NaN last, so it is chosen; 15.0.9 sorts NaN as 0 and chooses the valid one
               (plugins/iob.js lastIOBDeviceStatus).

Each seed also carries a device IOB with a valid timestamp that both releases read the same way (no profile
needed), so the test knows the data loader has the seed without assuming the answer under test.
Any other release is held to what its own source does (release_expectations.py); HA must show what it serves.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from custom_components.nightscout_extended.api import parse_properties

from .version_stock import (
    STOCK_VERSION, await_stock, iso, millis, named_read_subject, parked_collections, read_subject, request, require,
    seeded_collections,
)
from .stock_contract import StockContract
from .compatibility import markers_in
from .release_expectations import expectation_for

AAPS_COB = 25
LOOP_COB = 18
EXPECTED = {
    "15.0.9": {"aaps_stale": None, "aaps_fresh": (AAPS_COB, "OpenAPS"), "loop_no_profile": (LOOP_COB, "Loop"),
               "iob_bad_time": 2.2},
    "14.2.6": {"aaps_stale": (AAPS_COB, "OpenAPS"), "aaps_fresh": (AAPS_COB, "OpenAPS"), "loop_no_profile": None,
               "iob_bad_time": 3.3},
}


# Which change decides each case (docs/parity/nightscout-versions.md).
CHANGES = {"aaps_stale": "D-18", "aaps_fresh": "D-18", "loop_no_profile": "D-18", "iob_bad_time": "D-19"}
_RELEASE_EXPECTED: dict = {}


@pytest.fixture(scope="module", autouse=True)
def _release_expected(native_lib):
    """What the connected release's own code serves for each case (release_expectations.py)."""
    _RELEASE_EXPECTED.clear()
    _RELEASE_EXPECTED.update(expectation_for(STOCK_VERSION, EXPECTED, CHANGES, native_lib))
    yield


def _expected(case: str):
    require(case in _RELEASE_EXPECTED, f"no expectation derived for {case}")
    return _RELEASE_EXPECTED[case]


def _oid() -> str:
    return uuid4().hex[:24]


def _profile(now: datetime) -> dict:
    at = now - timedelta(days=1)
    schedule = {"basal": 0.8, "sens": 50, "carbratio": 10, "target_low": 90, "target_high": 110}
    return {"_id": _oid(), "date": millis(at), "created_at": iso(at), "startDate": iso(at), "defaultProfile": "Dev",
            "units": "mg/dl",
            "store": {"Dev": {"dia": 3, "carbs_hr": 20, "units": "mg/dl", "timezone": "Etc/UTC",
                              **{k: [{"time": "00:00", "value": v, "timeAsSeconds": 0}] for k, v in schedule.items()}}}}


def _entries(now: datetime) -> list[dict]:
    return [{"_id": _oid(), "type": "sgv", "date": millis(when), "dateString": iso(when), "sysTime": iso(when),
             "utcOffset": 0, "sgv": 110 + index, "direction": "Flat", "device": "devices-cgm"}
            for index, when in enumerate((now - timedelta(minutes=10), now - timedelta(minutes=5), now))]


def _status(when: datetime, **body: object) -> dict:
    return {"_id": _oid(), "created_at": iso(when), "device": "openaps://parity", **body}


def _world(case: str, now: datetime) -> tuple[dict[str, list[dict]], float]:
    """The seed for one case and the device IOB value that shows the loader has it."""
    if case in ("aaps_stale", "aaps_fresh"):
        when = now - timedelta(minutes=20 if case == "aaps_stale" else 2)
        signal = 1.37 if case == "aaps_stale" else 1.41
        status = _status(when, openaps={"suggested": {"COB": AAPS_COB, "bg": 120},  # no timestamp, as AAPS
                                        "iob": {"iob": signal, "timestamp": iso(when)}})
        return {"entries": _entries(now), "devicestatus": [status], "profile": [_profile(now)]}, signal
    if case == "loop_no_profile":
        when = now - timedelta(minutes=2)
        status = _status(when, device="loop://parity", loop={"cob": {"cob": LOOP_COB, "timestamp": iso(when)},
                                                             "iob": {"iob": 0.66, "timestamp": iso(when)}})
        return {"entries": _entries(now), "devicestatus": [status]}, 0.66
    if case == "iob_bad_time":
        valid, bad = now - timedelta(minutes=5), now - timedelta(minutes=3)
        rows = [_status(valid, openaps={"iob": {"iob": 2.2, "timestamp": iso(valid)}}),
                _status(bad, openaps={"iob": {"iob": 3.3, "timestamp": "not a time"}})]
        return {"entries": _entries(now), "devicestatus": rows}, None
    raise AssertionError(case)


@pytest.fixture(scope="module")
def isolated(stock, native_lib):
    contract = StockContract.from_stock_lib(native_lib)
    status, _, body = request("/swagger.json")
    require(status == 200, "published v1 Swagger was unavailable")
    contract.verify_served_v1(body)
    with parked_collections(stock, ("treatments", "devicestatus", "profile")), named_read_subject(stock) as name:
        yield contract, name


def _served(stock, isolated, case: str) -> dict:
    contract, name = isolated
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    world, signal = _world(case, now)
    with seeded_collections(stock, world, []):
        reader = read_subject(stock, name, contract)
        served: dict = {}

        def loaded() -> bool:
            status, _, props = request("/api/v2/properties/bgnow,iob,cob", headers=reader.headers)
            if status != 200 or not isinstance(props, dict):
                return False
            iob = props.get("iob") or {}
            ready = (props.get("bgnow") or {}).get("last") == 112 and iob.get("source") in ("OpenAPS", "Loop") and (
                iob.get("iob") == signal if signal is not None else iob.get("iob") in (2.2, 3.3))
            if ready:
                served.update(props)
            return ready

        await_stock(loaded, f"the {case} seed in the data loader")
        print(f"{case} on {STOCK_VERSION}: iob={served['iob']!r} cob={served['cob']!r}")
        return served


@pytest.mark.parametrize("case", ["aaps_stale", "aaps_fresh", "loop_no_profile"])
def test_device_cob_selection(stock, isolated, case):
    """D-18: which device COB is served, or none."""
    served = _served(stock, isolated, case)
    cob = served["cob"]
    expected = _expected(case)
    shown = parse_properties(served)
    if expected is None:
        assert cob in ({}, None) or cob.get("cob") is None, f"{case}: expected no COB, served {cob!r}"
        assert shown.cob is None, f"{case}: the integration shows COB {shown.cob} where stock serves none"
    else:
        assert (cob.get("cob"), cob.get("source")) == expected, f"{case}: served {cob!r}"
        assert (shown.cob, shown.cob_source) == expected, "the integration shows other COB than stock serves"


def test_device_iob_with_unparseable_timestamp(stock, isolated):
    """D-19: which of two device IOBs is chosen when the newer one's timestamp does not parse."""
    served = _served(stock, isolated, "iob_bad_time")
    iob = served["iob"]
    assert (iob.get("iob"), iob.get("source")) == (_expected("iob_bad_time"), "OpenAPS"), iob
    shown = parse_properties(served)
    assert (shown.iob, shown.iob_source) == (iob["iob"], "OpenAPS"), "the integration shows other IOB than stock"


def test_sgv_uploaded_through_v3_is_the_current_reading(stock, isolated, native_lib):
    """D-20 follow-up: API v3 stores created_at on entries by default (api3/const.json:5
    API3_CREATED_AT_FALLBACK_ENABLED true, generic/collection.js parseDate), and 14.2.6's loader dates a record by
    created_at (lib/data/ddata.js:38-40), so an SGV uploaded through v3 (as AndroidAPS does) is the current
    reading on both releases."""
    from .test_v3_api import call, subject

    contract, name = isolated
    if not markers_in(native_lib.parent)["D-27"]:
        # 14.1.0's API v3 3.0.0-alpha (lib/api3/security.js authenticate) refuses a plain-HTTP request before
        # anything else, so no v3 upload reaches it here; that refusal is what this release does.
        reply = call("POST", "/api/v3/entries", body={"date": millis(datetime.now(UTC)), "type": "sgv", "sgv": 140})
        assert (reply.status, (reply.body or {}).get("message")) == (403, "Not using SSL/TLS"), reply
        return
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    world = {"entries": _entries(now), "devicestatus": []}
    with seeded_collections(stock, world, []), subject(stock, ["admin"]) as uploader:
        reader = read_subject(stock, name, contract)
        await_stock(lambda: (request("/api/v2/properties/bgnow", headers=reader.headers)[2].get("bgnow") or {})
                    .get("last") == 112, "the seeded readings")
        when = millis(datetime.now(UTC)) - 5_000
        reply = call("POST", "/api/v3/entries", token=uploader["token"],
                     body={"date": when, "app": "parity-devices", "device": "parity-v3-cgm", "type": "sgv",
                           "sgv": 140, "direction": "Flat"})
        assert reply.status == 201, reply
        try:
            await_stock(lambda: (request("/api/v2/properties/bgnow", headers=reader.headers)[2].get("bgnow") or {})
                        .get("last") == 140, "the v3 reading as current", timeout=60)
        finally:
            call("DELETE", f"/api/v3/entries/{reply.body['identifier']}", token=uploader["token"],
                 params={"permanent": "true"})
