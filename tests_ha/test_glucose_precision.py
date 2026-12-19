"""Precision checks on loaded HA entities from synthetic Nightscout wire data."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction
import json
from math import isfinite, ulp

import pytest
from homeassistant.components.sensor import DATA_COMPONENT, async_rounded_state
from homeassistant.const import CONF_URL, STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.util.unit_conversion import BloodGlucoseConcentrationConverter
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.api import PROPERTIES
from custom_components.nightscout_extended.const import DOMAIN

from signal_site import _mock_disabled_ages, _mock_v1_sgv

URL = "https://precision.example.invalid"
SOURCE = datetime(2026, 1, 8, 12, 0, 3, 125000, tzinfo=UTC)
OBSERVATION = SOURCE + timedelta(minutes=4)
FORECAST_TIMES = (SOURCE + timedelta(minutes=15, seconds=2), SOURCE + timedelta(minutes=30, seconds=2))
WIRE_THRESHOLDS = {"bgLow": 48, "bgTargetBottom": 96, "bgTargetTop": 183, "bgHigh": 208}
ENTITY_IDS = (
    "sensor.precision_glucose",
    "sensor.precision_glucose_change",
    "sensor.precision_forecast_in_15_minutes",
    "sensor.precision_forecast_in_30_minutes",
)

# HA Core 2026.10.4, homeassistant/util/unit_conversion.py:
# the stipulated glucose molar mass (180.16) divided by 10.
HA_MGDL_PER_MMOL = Fraction("18.016")
MGDL = "mg/dL"
MMOL = "mmol/L"


def milliseconds(timestamp):
    return round(timestamp.timestamp() * 1000)


async def load_site(hass, http, freezer, units, readings, *, source=SOURCE):
    freezer.move_to(OBSERVATION)
    current, change, *predicted = readings
    bgnow = {"last": current}
    if source is not None:
        bgnow["mills"] = milliseconds(source)
    properties = {
        "bgnow": bgnow,
        "delta": {"mgdl": change},
        "direction": {"value": "Flat"},
        # Reverse wire order to separately verify the forecast's public chronological order.
        "ar2": {"forecast": {"predicted": [
            {"mills": milliseconds(when), "mgdl": value}
            for when, value in reversed(tuple(zip(FORECAST_TIMES, predicted, strict=True)))
        ]}},
    }
    http.get(f"{URL}/api/v1/status.json", json={"settings": {
        "units": units, "thresholds": WIRE_THRESHOLDS,
    }})
    http.get(f"{URL}/api/v3/version", status=404)
    http.get(f"{URL}/api/v2/properties/bgnow", json={"bgnow": bgnow})
    http.get(f"{URL}/api/v2/properties/{PROPERTIES}", json=properties)
    http.get(f"{URL}/api/v1/treatments.json", json=[])
    _mock_disabled_ages(http, site_url=URL)
    _mock_v1_sgv(http, site_url=URL)

    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="Precision", data={CONF_URL: URL})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def assert_numeric_state(hass, entity_id, native, unit):
    state = hass.states.get(entity_id)
    entity = hass.data[DATA_COMPONENT].get_entity(entity_id)
    assert entity is not None
    assert entity.native_value == native
    assert state.attributes["unit_of_measurement"] == unit
    assert state.attributes["native_mgdl"] == native
    expected = Fraction(str(native))
    expected_state = native
    if unit == MMOL:
        expected /= HA_MGDL_PER_MMOL
        convert = BloodGlucoseConcentrationConverter.converter_factory(MGDL, MMOL)
        expected_state = convert(float(native))

    actual = entity.state
    assert type(actual) in (int, float)
    reference = float(expected)
    error = abs(actual - reference)
    absolute_limit = 2e-14 if unit == MMOL else 2e-13
    assert isfinite(actual) and error <= min(absolute_limit, 3 * ulp(reference)), (
        f"{entity_id}: {actual} {unit} differs from {expected} ({reference}) "
        f"by {error}; 3 ULPs and {absolute_limit} {unit} allowed"
    )

    # HA Core 2026.10.4 Entity._stringify_state gives floats 15 significant
    # digits and uses str() for ints. The exact serialized assertion still
    # rejects truncation or early display rounding (e.g. 95.9999 mg/dL).
    expected_wire = f"{expected_state:.15}" if type(expected_state) is float else str(expected_state)
    assert state.state == expected_wire


@pytest.mark.parametrize(("site_units", "starting_unit", "suggested_precision"), [
    pytest.param("mg/dl", MGDL, 0, id="mgdl-default"),
    pytest.param("mmol", MMOL, 1, id="mmol-default"),
])
@pytest.mark.parametrize("readings", [
    pytest.param((95.9999, -7.534, 96, 183.0001), id="fractional-low-and-negative-change"),
    pytest.param((183, 9.875, 208.0001, 181.058), id="inclusive-high-and-positive-change"),
    pytest.param((208, 0, 207.9999, 183), id="urgent-high-edge-and-zero-change"),
])
async def test_loaded_entities_keep_wire_precision_through_unit_changes(
    hass, aioclient_mock, freezer, site_units, starting_unit, suggested_precision, readings,
):
    entry = await load_site(hass, aioclient_mock, freezer, site_units, readings)
    try:
        registry = er.async_get(hass)
        for entity_id, native in zip(ENTITY_IDS, readings, strict=True):
            assert_numeric_state(hass, entity_id, native, starting_unit)
            assert registry.async_get(entity_id).options["sensor"]["suggested_display_precision"] == suggested_precision

        # Change each loaded sensor through HA's registry, then exercise the ordinary poll
        # in each direction. The raw values and the curve must be invariant to that display choice.
        other_unit = MGDL if starting_unit == MMOL else MMOL
        for unit in (other_unit, starting_unit):
            for entity_id in ENTITY_IDS:
                options = dict(registry.async_get(entity_id).options["sensor"])
                registry.async_update_entity_options(entity_id, "sensor", {**options, "unit_of_measurement": unit})
            await hass.async_block_till_done()
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            for entity_id, native in zip(ENTITY_IDS, readings, strict=True):
                assert_numeric_state(hass, entity_id, native, unit)
            glucose = hass.states.get(ENTITY_IDS[0])
            assert glucose.attributes["source_time"] == SOURCE.isoformat()
            assert hass.states.get("sensor.precision_last_reading").state == SOURCE.isoformat(timespec="seconds")
            assert glucose.attributes["thresholds_mgdl"] == {
                "urgent_low": 48, "low": 96, "high": 183, "urgent_high": 208,
            }
            for entity_id, when in zip(ENTITY_IDS[2:], FORECAST_TIMES, strict=True):
                forecast = hass.states.get(entity_id)
                assert forecast.attributes["source_time"] == SOURCE.isoformat()
                assert forecast.attributes["forecast_time"] == when.isoformat()
            assert hass.states.get(ENTITY_IDS[3]).attributes["forecast"] == [
                {"time": when.isoformat(), "mgdl": value}
                for when, value in zip(FORECAST_TIMES, readings[2:], strict=True)
            ]
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("site_units", "unit", "presentation"), [
    pytest.param("mg/dl", MGDL, ("181", "181.1", "181.059"), id="mgdl"),
    pytest.param("mmol", MMOL, ("10", "10.0", "10.050"), id="mmol"),
])
async def test_ha_display_precision_changes_presentation_only(
    hass, aioclient_mock, freezer, site_units, unit, presentation,
):
    native = 181.05867453124986
    entry = await load_site(hass, aioclient_mock, freezer, site_units, (native, -2.703, 169.125, 183.0001))
    try:
        entity_id = ENTITY_IDS[0]
        assert_numeric_state(hass, entity_id, native, unit)
        entity = hass.data[DATA_COMPONENT].get_entity(entity_id)
        numeric_state = entity.state
        public_state = hass.states.get(entity_id).state
        # The fixture itself witnesses HA's native serialization boundary.
        assert float(public_state) != numeric_state

        template = Template(
            "{{ [states(entity_id), state_attr(entity_id, 'native_mgdl'), "
            "state_attr(entity_id, 'source_time'), states(entity_id, rounded=True, with_unit=False)] | to_json }}",
            hass,
        )
        registry = er.async_get(hass)
        options = dict(registry.async_get(entity_id).options)
        for precision, expected in zip((0, 1, 3), presentation, strict=True):
            sensor_options = {**options["sensor"], "display_precision": precision}
            registry.async_update_entity_options(entity_id, "sensor", sensor_options)
            await hass.async_block_till_done()
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()

            assert registry.async_get(entity_id).options == {**options, "sensor": sensor_options}
            assert_numeric_state(hass, entity_id, native, unit)
            assert entity.state == numeric_state
            state = hass.states.get(entity_id)
            assert state.state == public_state
            assert state.attributes["source_time"] == SOURCE.isoformat()
            assert async_rounded_state(hass, entity_id, state) == expected
            assert expected != public_state

            rendered = template.async_render({"entity_id": entity_id}, parse_result=False)
            assert json.loads(rendered) == [public_state, native, SOURCE.isoformat(), expected]
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("readings", "source"), [
    pytest.param((0, 0, 0, None), SOURCE, id="zeros-and-null"),
    pytest.param((None, "NaN", "Infinity", "-Infinity"), None, id="missing-and-nonfinite"),
    pytest.param(("2e309", None, False, "bad-number"), SOURCE, id="overflow-boolean-and-invalid"),
])
async def test_loaded_mmol_entities_distinguish_zero_from_missing_and_nonfinite(
    hass, aioclient_mock, freezer, readings, source,
):
    entry = await load_site(hass, aioclient_mock, freezer, "mmol", readings, source=source)
    try:
        for entity_id, wire in zip(ENTITY_IDS, readings, strict=True):
            state = hass.states.get(entity_id)
            assert state.attributes["unit_of_measurement"] == MMOL
            if type(wire) is int and wire == 0:
                assert_numeric_state(hass, entity_id, 0, MMOL)
            else:
                assert state.state == STATE_UNKNOWN
                assert "native_mgdl" not in state.attributes

        glucose = hass.states.get(ENTITY_IDS[0])
        last = hass.states.get("sensor.precision_last_reading")
        if source is None:
            assert "source_time" not in glucose.attributes
            assert last.state == STATE_UNKNOWN
        else:
            assert glucose.attributes["source_time"] == source.isoformat()
            assert last.state == source.isoformat(timespec="seconds")
        curve = hass.states.get(ENTITY_IDS[3]).attributes["forecast"]
        expected = [{"time": FORECAST_TIMES[0].isoformat(), "mgdl": 0}] if type(readings[2]) is int else []
        assert curve == expected
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
