"""Compare shared treatment inputs with the running, pinned stock Nightscout."""

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from urllib.parse import urlencode

from homeassistant.helpers import issue_registry
import pytest

from conftest import HERE, node, report

from custom_components.nightscout_extended.api import NightscoutClient, NightscoutData, parse_treatments
from custom_components.nightscout_extended.const import DOMAIN
from custom_components.nightscout_extended.coordinator import NightscoutCoordinator
from custom_components.nightscout_extended.diagnostics import async_get_config_entry_diagnostics

MARKER = "parity-treatment-runtime"
START = "2026-01-12T13:00:00.000Z"
START_MILLS = 1768222800000


@pytest.fixture
def native_treatments(stock):
    # Direct Mongo writes preserve the wire shapes that the v1 POST purifier can change.
    cases = [
        {},
        {"duration": 30},
        {"duration": "30"},
        {"duration": 0},
        {"duration": -5},
        {"duration": "not-a-number"},
        {"duration": [30]},
        {"duration": "0x1e"},
        {"duration": "1_0"},
        {"durationInMilliseconds": 1830001},
        {"durationInMilliseconds": "1830001", "duration": 45},
        {"durationInMilliseconds": 0, "duration": 45},
        {"mills": START_MILLS - 60000, "duration": 30},
        {"carbs": "6.5", "insulin": [1.25], "duration": "30"},
        {"carbs": "invalid", "insulin": 2.5, "duration": 30},
        {"carbs": 0, "insulin": 0},
        {"duration": 30, "endmills": START_MILLS + 1800001},
    ]
    rows = [
        {
            "enteredBy": MARKER,
            "created_at": START,
            "eventType": "Temp Basal",
            "notes": f"case {key}",
            **values,
        }
        for key, values in enumerate(cases)
    ]
    selector = json.dumps({"enteredBy": MARKER})
    stock.mongo(f"""
        db.treatments.deleteMany({selector});
        const rows = {json.dumps(rows)};
        rows.push(Object.assign({{}}, rows[0], {{notes: "NumberLong", duration: NumberLong("30")}}));
        rows.push(Object.assign({{}}, rows[0], {{notes: "Decimal128", duration: NumberDecimal("30.25")}}));
        db.treatments.insertMany(rows);
    """)
    try:
        query = urlencode({
            "find[created_at][$gte]": START,
            "find[created_at][$lte]": START,
            "find[enteredBy]": MARKER,
            "count": len(rows) + 3,
        })
        wire = stock.get("/api/v1/treatments.json?" + query)
        assert len(wire) == len(rows) + 2
        yield wire
    finally:
        stock.mongo(f"db.treatments.deleteMany({selector});")


def test_shared_inputs_match_native_stock(native_lib, native_treatments):
    observed = node(
        HERE / "test_treatment_calendar_native.mjs",
        {"lib": str(native_lib), "rows": native_treatments},
    )
    treatments = {item.uid: item for item in parse_treatments(native_treatments)}
    wire = {item["_id"]: item for item in native_treatments}
    assert len(treatments) == len(wire) == len(observed)
    mismatches = []
    for expected in observed:
        uid = expected["uid"]
        item = treatments[uid]
        raw = wire[uid]
        assert expected["general_end"] == ("endmills" in raw)
        fields = {
            "start_mills": (item.time.timestamp() * 1000, expected["mills"]),
            "carbs_served": (item.carbs, raw.get("carbs") or None),
            "insulin_served": (item.insulin, raw.get("insulin") or None),
            "notes": (item.notes, raw["notes"]),
            "event_type": (item.event_type, raw["eventType"]),
        }
        # 15.0.6 computes endmills for temporary basals. Compare the shared duration cases
        # with its consumer. Explicit/newer ends and malformed durations have HA-specific rules.
        if "duration" in raw and "durationInMilliseconds" not in raw and "endmills" not in raw:
            if expected["temp_basal_end"] is not None:
                fields["temp_basal_end"] = (
                    item.end_time.timestamp() * 1000 if item.end_time is not None else None,
                    expected["temp_basal_end"],
                )
        mismatches.extend(
            {"what": field, "case": raw["notes"], "actual": actual, "expected": oracle}
            for field, (actual, oracle) in fields.items()
            if actual != oracle
        )
    assert not mismatches, report(mismatches)


@pytest.mark.parametrize(
    ("values", "end_offset_ms", "duration_min"),
    [
        ({"durationInMilliseconds": "1830001"}, 1830001, 31),
        ({"durationInMilliseconds": 1830001, "duration": "45"}, 1830001, 45),
        ({"durationInMilliseconds": 0, "duration": 45}, None, 45),
        ({"durationInMilliseconds": "wrong", "duration": 45}, None, 45),
        ({"duration": "wrong"}, 0, None),
        ({"duration": 0}, 0, 0),
        ({"duration": -5}, -300000, -5),
        ({"duration": "1e300"}, None, 1e300),
        ({"duration": 30, "endmills": START_MILLS + 1800001}, 1800001, 30),
    ],
)
def test_ha_general_treatment_projection(values, end_offset_ms, duration_min):
    """Product contract for dates and duration shapes without a shared stock calendar oracle."""
    [item] = parse_treatments([{
        "created_at": START,
        "carbs": 0,
        "insulin": 1.25,
        "notes": "a sibling",
        **values,
    }])
    assert item.duration_min == duration_min
    assert item.end_time == (
        None if end_offset_ms is None else datetime.fromtimestamp(
            (START_MILLS + end_offset_ms) / 1000, timezone.utc,
        )
    )
    assert item.notes == "a sibling"
    assert item.carbs is None
    assert item.insulin == 1.25


def test_explicit_mills_uses_original_instant_even_if_created_at_disagrees():
    [item] = parse_treatments([
        {"created_at": START, "mills": 0},
        {"created_at": START, "mills": "bad"},
    ])
    assert item.time == datetime(1970, 1, 1, tzinfo=timezone.utc)


def test_treatment_warnings_are_counted_and_do_not_discard_siblings(caplog):
    client = NightscoutClient(None, "https://stock.invalid", None)
    private_value = "synthetic-free-text"
    rows = [
        {"_id": "first", "created_at": START, "duration": private_value, "carbs": 5, "insulin": 2.5},
        {"_id": "second", "created_at": START, "mills": private_value, "carbs": 7},
        {"_id": "third", "created_at": START, "carbs": None, "insulin": 0},
    ]
    first = NightscoutData()
    first.treatments = client._parse_treatment_poll(rows, first)
    second = NightscoutData()
    second.treatments = client._parse_treatment_poll(rows, second)
    assert first.treatment_issues == second.treatment_issues == {
        "treatment_quantity_invalid": {"duration": 1},
        "treatment_time_invalid": 1,
    }
    assert [item.uid for item in first.treatments] == ["first", "third"]
    assert first.treatments[0].insulin == 2.5
    assert first.treatments[0].carbs == 5
    assert first.treatments[1].insulin is None
    assert first.treatments[1].carbs is None
    messages = [entry.message for entry in caplog.records if entry.levelname == "WARNING"]
    assert len(messages) == 2
    assert any("treatment_quantity_invalid" in message and "duration" in message for message in messages)
    assert any("treatment_time_invalid" in message for message in messages)
    assert private_value not in caplog.text
    clear = NightscoutData()
    clear.treatments = client._parse_treatment_poll([], clear)
    assert clear.treatment_issues == {}


async def test_treatment_repair_appears_and_clears(hass):
    data = NightscoutData(treatment_issues={"treatment_quantity_invalid": {"duration": 1}})
    entry = SimpleNamespace(entry_id="stock_treatment_fixture", data={}, options={})
    coordinator = SimpleNamespace(hass=hass, config_entry=entry, data=data, status={})
    entry.runtime_data = coordinator
    issue_id = f"malformed_treatments_{entry.entry_id}"
    registry = issue_registry.async_get(hass)

    NightscoutCoordinator._update_treatment_issue(coordinator, data)
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["treatment_issues"] == {"treatment_quantity_invalid": {"duration": 1}}

    data.treatment_issues.clear()
    NightscoutCoordinator._update_treatment_issue(coordinator, data)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
