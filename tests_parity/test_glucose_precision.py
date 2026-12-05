"""Pinned stock, installed Home Assistant and bundled-card glucose precision.

The latest fractional reading exercises actual HA legacy and v3 polls. Legacy
also checks delta, a CGM error and an empty collection. The boundary matrix
bulk-reads stored rows, then replays those historical observations through
the loaded coordinator/entity at their source times without one poll per case.
"""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4

import pytest
from homeassistant.components.sensor import DATA_COMPONENT
from homeassistant.const import CONF_API_KEY, CONF_UNIT_OF_MEASUREMENT, CONF_URL, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity import FLOAT_PRECISION
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import BloodGlucoseConcentrationConverter
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended import coordinator as integration_coordinator

from . import test_version_parity as parity
from .conftest import BASE_URL, HERE, ROOT, approved_exceptions, note_wire_evidence
from .stock_contract import StockContract
from .support import node, report
from .test_stock_parity import _compare_current_text, _css_colour
from .version_stock import (
    EPOCH, PROPERTIES, STOCK_VERSION, StockReads, _assert_disposable,
    alternate_seed_rows, await_stock, iso, millis, named_read_subject, read_subject, request,
    require, seeded_collections, synthetic_data,
)
from .wire_trace import HAReadEvidence

CARD = ROOT / "custom_components/nightscout_extended/www/nightscout-glucose-card.js"
JS = HERE / "js"
UNITS = ((parity.MGDL, "mg/dl"), (parity.MMOL, "mmol"))
ROUNDING_WITNESSES = (181.055, 181.059, 181.063)
BADGES = {"urgent_low": "Urgent low alarm", "low": "Low alarm",
          "high": "High alarm", "urgent_high": "Urgent high alarm"}
ERROR_CODE = 9


def _document(when, value):
    return {
        "_id": uuid4().hex[:24], "type": "sgv", "date": millis(when), "dateString": iso(when),
        "sgv": value, "direction": "Flat", "device": "precision-parity-synthetic",
    }


def _values(settings):
    # The stock MGDL custom profile sets urgent-low to zero, outside the normal
    # glucose range. The separate CGM-error scenario exercises non-reading data.
    display_edges = {39, 39.9, 40, 40.1, 399.9, 400, 400.1, 401}
    thresholds = settings["thresholds"]
    return sorted(set(ROUNDING_WITNESSES) | display_edges | {
        round(edge + step, 3) for edge in thresholds.values() for step in (-1, -0.1, 0, 0.1, 1)
        if edge + step >= 39
    })


@pytest.fixture(scope="module")
def precision_site(stock, native_lib):
    _assert_disposable()
    contract = StockContract.from_stock_lib(native_lib)
    status, media, published = request("/swagger.json")
    require(status == 200 and media.split(";")[0] == "application/json", "precision stock v1 Swagger")
    contract.verify_served_v1(published)
    wire = StockReads(contract)
    original_status = wire.exchange("/api/v1/status.json")
    require(original_status.get("version") == STOCK_VERSION, "precision stock version")
    settings = original_status["settings"]

    anchor = datetime.now(UTC).replace(microsecond=321000) - timedelta(seconds=45)
    documents, _ = synthetic_data(anchor)
    latest = documents["entries"][-1]
    latest["sgv"] = ROUNDING_WITNESSES[1]
    # Give boundary rows unique subsecond timestamps near midday UTC. Stock and
    # the card can evaluate daytime paint at a fresh time without changing dates.
    noon = (anchor - timedelta(days=1)).replace(hour=12, minute=0, second=0)
    grid = [_document(noon + timedelta(milliseconds=137 * index), value)
            for index, value in enumerate(_values(settings))]
    documents["entries"] = [*documents["entries"][:-1], *grid, latest]
    error = _document(anchor, ERROR_CODE)
    error["units"] = "mmol/L"  # A raw error number must never become a glucose reading.

    with seeded_collections(stock, documents, [error]), named_read_subject(stock) as name:
        reader = read_subject(stock, name, contract)
        wire.attest_legacy_subject(reader, name)
        parity._permissions(wire, reader)
        permissions = parity.v3_result(wire.exchange("/api/v3/status", subject=reader))
        require(permissions["apiPermissions"] == dict.fromkeys(parity.READABLE, "r"),
                "precision reader permissions differ")
        yield contract, name, wire, reader, settings, anchor, grid, documents, error


def _raw_entries(wire, reader, anchor, api):
    name = "entries" if api == 3 else "entries/sgv.json"
    query = parity._collection_query("entries", api, anchor)
    query["limit" if api == 3 else "count"] = "90"
    return wire.exchange(f"/api/v{api}/{name}", subject=reader, params=query)


def _native_grid(wire, reader, anchor, rows):
    ids = {row["_id"] for row in rows}
    for api in (1, 2, 3):
        received = parity._seed_rows(_raw_entries(wire, reader, anchor, api), ids, api)
        for seed in rows:
            row = received[seed["_id"]]
            assert type(row.get("sgv")) in (int, float), f"v{api}: seeded SGV must be a JSON number"
            assert row["sgv"] == seed["sgv"], f"v{api}: seeded SGV changed numeric precision"
            assert type(row["date"]) is int and row["date"] == seed["date"], (
                f"v{api}: seeded SGV changed measurement clock"
            )
            if api != 3 or "dateString" in row:
                assert parity.instant(row["dateString"]) == _source_time(row)
    # The matrix consumes the actual GET rows, including the fractional values.
    # Both published Entry schemas admit numbers. This is not an uploader claim.
    return received


def _source_time(row):
    return EPOCH + timedelta(milliseconds=row["date"])


def _site_unit(settings):
    return "mmol" if settings["units"].lower().startswith("mmol") else "mg/dl"


def _native_render(native_lib, settings, css, cases, now, units):
    return node(JS / "native_display.mjs", {
        "lib": str(native_lib), "settings": {**settings, "units": units},
        "css": css, "now": now.isoformat(), "cases": cases,
    })


def _native_alarms(native_lib, settings, cases, now):
    return node(JS / "native_alarm.mjs", {"lib": str(native_lib), "cases": [
        {"settings": settings, "entry": {"mgdl": row["sgv"], "mills": row["date"]}, "now": millis(now)}
        for row in cases
    ]})


async def _display_unit(hass, entities, unit):
    registry = er.async_get(hass)
    for key in ("glucose", "glucose_delta"):
        registry.async_update_entity_options(entities[key].entity_id, "sensor", {CONF_UNIT_OF_MEASUREMENT: unit})
    await hass.async_block_till_done()


def _snapshot(hass, entities):
    component = hass.data[DATA_COMPONENT]
    unformatted = {}
    for role in ("glucose", "glucose_delta"):
        entity = component.get_entity(entities[role].entity_id)
        assert entity is not None, f"missing installed HA entity for {role}"
        unformatted[role] = entity.state
    return {
        "glucose": parity._state(hass, entities, "glucose").as_dict(),
        "delta": parity._state(hass, entities, "glucose_delta").as_dict(),
        "last": parity._state(hass, entities, "last_reading").as_dict(),
        "unformatted": unformatted,
    }


def _render(cases, now):
    return node(JS / "card_render.mjs", {"card": str(CARD), "now": now.isoformat(), "cases": cases})


def _check(mismatches, what, actual, expected, **case):
    if actual != expected:
        mismatches.append({"what": what, "actual": actual, "expected": expected, **case})


def _public_state(value):
    # Entity._stringify_state formats floats with FLOAT_PRECISION significant
    # digits when publishing to the state machine; the installed entity is unrounded.
    return format(value, f".{FLOAT_PRECISION}") if isinstance(value, float) else str(value)


def _sample_checks(mismatches, snapshot, row, unit, alarm, *, surface):
    raw = row["sgv"]
    when = _source_time(row)
    detail = {"sample_mgdl": raw, "display_unit": str(unit), "surface": surface}
    attrs = snapshot["glucose"]["attributes"]
    convert = BloodGlucoseConcentrationConverter.converter_factory(parity.MGDL, unit)
    converted = convert(raw)
    _check(mismatches, "glucose unit", attrs.get("unit_of_measurement"), unit, **detail)
    _check(mismatches, "unrounded HA glucose", snapshot["unformatted"]["glucose"], converted, **detail)
    _check(mismatches, "published HA glucose", snapshot["glucose"]["state"], _public_state(converted), **detail)
    _check(mismatches, "native HA glucose", attrs.get("native_mgdl"), raw, **detail)
    _check(mismatches, "glucose source time", attrs.get("source_time"), when.isoformat(), **detail)
    _check(mismatches, "HA timestamp entity", snapshot["last"]["state"],
           when.isoformat(timespec="seconds"), **detail)
    _check(mismatches, "simple alarm", attrs.get("simple_alarm"), alarm if raw > 39 else None, **detail)


def _has_v3_client():
    return callable(getattr(parity.NightscoutClient, "_select_v3", None))


async def test_stock_glucose_precision(hass, stock, native_lib, precision_site, monkeypatch, record_property):
    contract, _, wire, reader, expected_settings, anchor, grid, documents, _ = precision_site
    latest = documents["entries"][-1]
    await hass.async_add_executor_job(lambda: parity._await_reading(latest, reader, usable=True))
    by_id = await hass.async_add_executor_job(_native_grid, wire, reader, anchor, documents["entries"])
    live, rows = by_id[latest["_id"]], [by_id[seed["_id"]] for seed in grid]
    props = await hass.async_add_executor_job(lambda: wire.exchange(PROPERTIES, subject=reader))
    status = await hass.async_add_executor_job(lambda: wire.exchange("/api/v1/status.json", subject=reader))
    settings = status["settings"]
    assert {key: settings[key] for key in parity.SETTINGS} == {
        key: expected_settings[key] for key in parity.SETTINGS
    }
    assert (props["bgnow"]["last"], props["bgnow"]["mills"]) == (live["sgv"], live["date"])
    delta = props["delta"]
    expected_delta = await hass.async_add_executor_job(node, JS / "precision_oracle.mjs", {
        "lib": str(native_lib),
        "recent": {"mean": props["bgnow"]["mean"], "mills": live["date"]},
        "previous": {"mean": delta["previous"]["mean"], "mills": delta["times"]["previous"]},
    })
    assert delta["mgdl"] != 0
    assert expected_delta[_site_unit(settings)] == {key: delta[key] for key in ("mgdl", "display", "times")}
    css = (await hass.async_add_executor_job(stock.get_raw, "/css/main.css")).decode("utf-8")
    before = await hass.async_add_executor_job(parity._storage_fence, wire, reader)
    live_now = _source_time(live) + timedelta(minutes=1)
    noon = _source_time(rows[-1]) + timedelta(minutes=1)
    [live_alarm] = await hass.async_add_executor_job(_native_alarms, native_lib, settings, [live], live_now)
    alarms = await hass.async_add_executor_job(_native_alarms, native_lib, settings, rows, noon)
    cases = [{"mgdl": row["sgv"], "ageMs": millis(noon) - row["date"]} for row in rows]
    mismatches = []
    approved = approved_exceptions()
    record_property("precision_thresholds_mgdl", settings["thresholds"])
    record_property("precision_readback_cases", len(rows))

    async with parity._integration(hass, reader, contract) as (entry, entities, _routes):
        coordinator = entry.runtime_data
        original = coordinator.data
        _check(mismatches, "live coordinator glucose", original.glucose, live["sgv"])
        _check(mismatches, "live coordinator time", original.glucose_time, _source_time(live))
        _check(mismatches, "live coordinator delta", original.delta, delta["mgdl"])
        optional = {field.name for field in fields(original)}

        for unit, display_unit in UNITS:
            await _display_unit(hass, entities, unit)
            with monkeypatch.context() as clock:
                clock.setattr(dt_util, "utcnow", lambda: live_now)
                coordinator.async_set_updated_data(original)
                await hass.async_block_till_done()
                snapshot = _snapshot(hass, entities)
                _sample_checks(mismatches, snapshot, live, unit, live_alarm, surface="live")
                convert = BloodGlucoseConcentrationConverter.converter_factory(parity.MGDL, unit)
                attrs = snapshot["delta"]["attributes"]
                _check(mismatches, "delta unit", attrs.get("unit_of_measurement"), unit)
                converted_delta = convert(delta["mgdl"])
                _check(mismatches, "unrounded HA delta", snapshot["unformatted"]["glucose_delta"], converted_delta)
                _check(mismatches, "published HA delta", snapshot["delta"]["state"], _public_state(converted_delta))
                _check(mismatches, "native HA delta", attrs.get("native_mgdl"), delta["mgdl"])
                [card] = await hass.async_add_executor_job(_render, [snapshot], live_now)
                _check(mismatches, "rendered live delta", card["delta"], expected_delta[display_unit]["display"],
                       display_unit=display_unit)
                _check(mismatches, "rendered live alarm", card["alarm"], BADGES.get(live_alarm))
                [live_display] = await hass.async_add_executor_job(
                    _native_render, native_lib, settings, css, [live["sgv"]], live_now, display_unit,
                )
                _check(mismatches, "rendered live glucose", card["text"], live_display["text"],
                       display_unit=display_unit)
                if unit == parity.MMOL:
                    # Non-vacuous negative: one decimal using HA's factor would
                    # read 10.0 here, while the unchanged stock JS reads 10.1.
                    assert format(convert(live["sgv"]), ".1f") != live_display["text"]

                clock.setattr(dt_util, "utcnow", lambda: noon)
                snapshots = []
                for row, alarm in zip(rows, alarms, strict=True):
                    when = _source_time(row)
                    extra = {"alarm_glucose": row["sgv"], "alarm_glucose_time": when, "cgm_error_code": None}
                    coordinator.async_set_updated_data(replace(
                        original, glucose=row["sgv"], glucose_time=when, delta=None,
                        **{key: value for key, value in extra.items() if key in optional},
                    ))
                    await hass.async_block_till_done()
                    sample = _snapshot(hass, entities)
                    _sample_checks(mismatches, sample, row, unit, alarm, surface="wire-grid")
                    snapshots.append(sample)
                cards = await hass.async_add_executor_job(_render, snapshots, noon)
                native = await hass.async_add_executor_job(
                    _native_render, native_lib, settings, css, cases, noon, display_unit,
                )
                for row, card, display, alarm in zip(rows, cards, native, alarms, strict=True):
                    detail = {"sample_mgdl": row["sgv"], "display_unit": display_unit, "surface": "wire-grid"}
                    if difference := _compare_current_text(row["sgv"], card, display, approved):
                        mismatches.append({**difference, **detail})
                    actual_paint = {key: _css_colour(value) for key, value in card["paint"].items()}
                    native_paint = {key: _css_colour(value) for key, value in display["paint"].items()}
                    _check(mismatches, "rendered paint", actual_paint, native_paint, **detail)
                    _check(mismatches, "rendered alarm", card["alarm"], BADGES.get(alarm), **detail)
                coordinator.async_set_updated_data(original)
                await hass.async_block_till_done()

    after = await hass.async_add_executor_job(parity._storage_fence, wire, reader)
    assert after == before, "glucose precision observation changed the stock storage fence"
    assert not mismatches, report(mismatches)


@pytest.mark.skipif(os.environ.get("PARITY_SUBJECT") == "legacy" and not _has_v3_client(),
                    reason="historical product has no v3 client")
async def test_stock_glucose_precision_v3(hass, stock, native_lib, precision_site, monkeypatch):
    """Load authenticated v3 HA and observe the same one fractional source sample."""
    require(_has_v3_client(), "the current precision gate requires a v3 client")
    contract, _, wire, reader, settings, _, _, documents, _ = precision_site
    latest = documents["entries"][-1]
    await hass.async_add_executor_job(lambda: parity._await_reading(latest, reader, usable=True))
    body = await hass.async_add_executor_job(lambda: wire.exchange(
        "/api/v3/entries", subject=reader, params={"type": "sgv", "date$eq": str(latest["date"]), "limit": "2"},
    ))
    [row] = parity.v3_result(body)
    assert type(row["sgv"]) in (int, float) and (row["sgv"], row["date"]) == (latest["sgv"], latest["date"])
    assert row["identifier"] == latest["_id"]
    before = await hass.async_add_executor_job(parity._storage_fence, wire, reader)
    now = _source_time(row) + timedelta(minutes=1)
    css = (await hass.async_add_executor_job(stock.get_raw, "/css/main.css")).decode("utf-8")
    [native] = await hass.async_add_executor_job(_native_render, native_lib, settings, css, [row["sgv"]], now, "mmol")
    [alarm] = await hass.async_add_executor_job(_native_alarms, native_lib, settings, [row], now)

    entry = MockConfigEntry(
        domain=parity.DOMAIN, unique_id=BASE_URL, title="Precision V3",
        data={CONF_URL: BASE_URL, CONF_API_KEY: reader.access, parity.CONF_USE_API_SECRET: False},
    )
    entry.add_to_hass(hass)
    evidence = HAReadEvidence(contract, reader.access)
    traces = async_get_clientsession(hass).trace_configs
    trace = evidence.trace_config(BASE_URL)
    traces.append(trace)
    mismatches = []
    try:
        require(await hass.config_entries.async_setup(entry.entry_id), "HA v3 precision setup failed")
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        require(coordinator.client.uses_v3 is True, "HA precision did not select v3")
        registry = er.async_get(hass)
        entities = {row.translation_key: row for row in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if row.platform == parity.DOMAIN}
        await _display_unit(hass, entities, parity.MMOL)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        require(coordinator.last_update_success and coordinator.client.uses_v3 is True, "HA v3 precision poll failed")
        v3_entries_read = any(
            (path, status, auth) == ("v3.entries", 200, "bearer") and proof != "rejected"
            for path, status, auth, proof in evidence.routes
        )
        require(v3_entries_read, "HA did not read stock v3 entries as the subject")
        _check(mismatches, "v3 coordinator glucose", coordinator.data.glucose, row["sgv"])
        _check(mismatches, "v3 coordinator time", coordinator.data.glucose_time, _source_time(row))
        snapshot = _snapshot(hass, entities)
        _sample_checks(mismatches, snapshot, row, parity.MMOL, alarm, surface="live-v3")
        [card] = await hass.async_add_executor_job(_render, [snapshot], now)
        _check(mismatches, "rendered v3 glucose", card["text"], native["text"])
        _check(mismatches, "rendered v3 alarm", card["alarm"], BADGES.get(alarm))
        assert not mismatches, report(mismatches)
        await _prove_v3_application(hass, coordinator, entities, evidence, row, alarm, monkeypatch)
    finally:
        try:
            if entry.state.name == "LOADED":
                require(await hass.config_entries.async_unload(entry.entry_id), "HA v3 precision unload failed")
                await hass.async_block_till_done()
        finally:
            traces.remove(trace)
            note_wire_evidence("v3", sorted(evidence.routes), sorted(evidence.schema_differences))
            require(not evidence.failures, f"HA v3 precision wire violations: {sorted(evidence.failures)}")

    after = await hass.async_add_executor_job(parity._storage_fence, wire, reader)
    assert after == before, "v3 precision observation changed the stock storage fence"


async def _prove_v3_application(hass, coordinator, entities, evidence, row, alarm, monkeypatch):
    """Discriminate source application after the untouched real-stock positive."""
    original_get = coordinator.client._get
    unchanged = {key: getattr(coordinator.data, key) for key in ("iob", "cob", "basal")}
    assert all(value is not None for value in unchanged.values()), "missing stock V2 derived witnesses"
    suppressed = []

    async def without_bgnow(path, *args, **kwargs):
        body = await original_get(path, *args, **kwargs)
        if path != PROPERTIES:
            return body
        # The stock response was traced unmodified. Hide just this one property
        # from the HA parser, retaining delta, direction, IOB, COB, basal and AR2.
        bgnow = body["bgnow"]
        suppressed.append((bgnow["last"], bgnow["mills"]))
        return {key: value for key, value in body.items() if key != "bgnow"}

    async def observe_phase(label):
        previous_routes = evidence.routes.copy()
        evidence.routes.clear()
        suppressed.clear()
        try:
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            require(coordinator.last_update_success and coordinator.client.uses_v3 is True, f"{label} refresh failed")
            require(suppressed == [(row["sgv"], row["date"])], f"{label} did not hide the exact V2 reading")
            require(any(
                path in {"v3.entries", "v3.history"} and status == 200 and auth == "bearer" and proof != "rejected"
                for path, status, auth, proof in evidence.routes
            ), f"{label} was missing a real V3 read using the exchanged bearer")
            assert {key: getattr(coordinator.data, key) for key in unchanged} == unchanged
            return _snapshot(hass, entities)
        finally:
            note_wire_evidence(label, sorted(evidence.routes), sorted(evidence.schema_differences))
            evidence.routes.update(previous_routes)

    with monkeypatch.context() as control:
        control.setattr(coordinator.client, "_get", without_bgnow)
        snapshot = await observe_phase("v3-without-v2-bgnow")
        mismatches = []
        _sample_checks(mismatches, snapshot, row, parity.MMOL, alarm, surface="v3-without-v2-bgnow")
        assert not mismatches, report(mismatches)

        # Bounded negative control: real V3 still responds. Dropping its
        # application must deprive the same precision checker of its input.
        control.setattr(integration_coordinator, "_apply_v3_glucose", lambda _data, _sample: None)
        snapshot = await observe_phase("v3-application-removed-control")
        assert snapshot["glucose"]["state"] in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        _sample_checks(mismatches, snapshot, row, parity.MMOL, alarm, surface="v3-application-removed-control")
        assert {"unrounded HA glucose", "native HA glucose", "glucose source time"} <= {
            item["what"] for item in mismatches
        }, "precision checker did not detect removal of V3 application"


def _adverse_calculations_ready(properties, error):
    bgnow = properties.get("bgnow") or {}
    delta = properties.get("delta") or {}
    if bgnow.get("last") is not None or delta.get("mgdl") is not None:
        return False
    errors = bgnow.get("errors") or []
    if error is None:
        return bgnow.get("mills") is None and not errors
    return any((row.get("mgdl"), row.get("mills")) == (error["sgv"], error["date"]) for row in errors)


def _await_adverse_calculations(wire, reader, error):
    def observed():
        status, _, properties = request(PROPERTIES, headers=reader.headers)
        return status == 200 and isinstance(properties, dict) and _adverse_calculations_ready(properties, error)

    await_stock(observed, "adverse precision bgnow and delta", timeout=120)
    # Record the contract-checked native response after both calculations settle.
    assert _adverse_calculations_ready(wire.exchange(PROPERTIES, subject=reader), error)


@pytest.mark.parametrize("adverse", ["cgm-error", "absent"])
async def test_stock_glucose_precision_adverse(
    hass, stock, native_lib, precision_site, monkeypatch, adverse,
):
    contract, name, wire, _, settings, anchor, _, documents, error = precision_site
    replacement = alternate_seed_rows(stock, "entries", documents["entries"], [error] if adverse == "cgm-error" else [])
    await hass.async_add_executor_job(replacement.__enter__)
    try:
        reader = await hass.async_add_executor_job(read_subject, stock, name, contract)
        expected_error = error if adverse == "cgm-error" else None
        await hass.async_add_executor_job(_await_adverse_calculations, wire, reader, expected_error)
        for api in (1, 2, 3):
            body = await hass.async_add_executor_job(_raw_entries, wire, reader, anchor, api)
            rows = parity.v3_result(body) if api == 3 else body
            assert [(row["sgv"], row["date"]) for row in rows] == (
                [(ERROR_CODE, error["date"])] if adverse == "cgm-error" else []
            )
        mismatches = []
        now = anchor + timedelta(minutes=1)
        css = (await hass.async_add_executor_job(stock.get_raw, "/css/main.css")).decode("utf-8")
        async with parity._integration(hass, reader, contract) as (entry, entities, _routes):
            data = entry.runtime_data.data
            assert data.glucose is None and data.delta is None
            for unit, display_unit in UNITS:
                await _display_unit(hass, entities, unit)
                with monkeypatch.context() as clock:
                    clock.setattr(dt_util, "utcnow", lambda: now)
                    entry.runtime_data.async_set_updated_data(data)
                    await hass.async_block_till_done()
                    snapshot = _snapshot(hass, entities)
                    attrs = snapshot["glucose"]["attributes"]
                    unknown = {STATE_UNKNOWN, STATE_UNAVAILABLE}
                    for signal in ("glucose", "delta"):
                        state = snapshot[signal]["state"]
                        if state not in unknown:
                            mismatches.append({"what": f"adverse HA {signal}", "actual": state,
                                               "expected": sorted(unknown), "case": adverse})
                    _check(mismatches, "adverse native mg/dL", attrs.get("native_mgdl"), None, case=adverse)
                    _check(mismatches, "adverse alarm", attrs.get("simple_alarm"), None, case=adverse)
                    code = ERROR_CODE if adverse == "cgm-error" else None
                    source_time = _source_time(error).isoformat() if adverse == "cgm-error" else None
                    _check(mismatches, "adverse CGM code", attrs.get("cgm_error_code"), code, case=adverse)
                    _check(mismatches, "adverse source time", attrs.get("source_time"), source_time, case=adverse)
                    [card] = await hass.async_add_executor_job(_render, [snapshot], now)
                    expected_text = "---"  # Card representation of a known empty native collection.
                    if code is not None:
                        [native] = await hass.async_add_executor_job(
                            _native_render, native_lib, settings, css, [code], now, display_unit,
                        )
                        expected_text = native["text"]
                    _check(mismatches, "adverse rendered glucose", card["text"], expected_text, case=adverse)
                    _check(mismatches, "adverse rendered delta/alarm", [card["delta"], card["alarm"]], ["", None],
                           case=adverse)
        assert not mismatches, report(mismatches)
    finally:
        await hass.async_add_executor_job(replacement.__exit__, None, None, None)
