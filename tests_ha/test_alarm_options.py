"""Test Home Assistant alarm options and refreshes with synthetic site settings."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_URL
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended import coordinator as coordinator_module
from custom_components.nightscout_extended.api import NightscoutAuthError, NightscoutConnectionError
from custom_components.nightscout_extended.const import (
    CONF_API_VERSION,
    CONF_SCAN_INTERVAL,
    CONF_SGV_HISTORY_DAYS,
    DOMAIN,
)

from signal_site import _mock_disabled_ages, _mock_v1_sgv


URL = "https://ns.example.com"
OVERRIDES = {
    "alarm_urgent_low_mgdl": 45,
    "alarm_low_mgdl": 75,
    "alarm_high_mgdl": 210.5,
    "alarm_urgent_high_mgdl": 450,
}
STATUS = {
    "settings": {
        "units": "mmol",
        "thresholds": {"bgLow": 50, "bgTargetBottom": 80, "bgTargetTop": 190, "bgHigh": 250},
        "alarmUrgentLow": True,
        "alarmLow": False,
        "alarmHigh": True,
        "alarmUrgentHigh": True,
    }
}
SITE_THRESHOLDS = {"urgent_low": 50, "low": 80, "high": 190, "urgent_high": 250}


async def _setup(hass, aioclient_mock, status=STATUS, options=None):
    aioclient_mock.get(f"{URL}/api/v1/status.json", json=status)
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json={})
    aioclient_mock.get(
        f"{URL}/api/v2/properties/bgnow,delta,direction,iob,cob,ar2,basal", json={}
    )
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    _mock_disabled_ages(aioclient_mock, site_url=URL)
    _mock_v1_sgv(aioclient_mock, site_url=URL)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: URL}, options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _form(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    return result


def _field(result, name):
    return next(field for field in result["data_schema"].schema if field.schema == name)


async def test_options_override_independently_and_clear(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock, options={"unrelated": True, CONF_SCAN_INTERVAL: 90})
    coordinator = entry.runtime_data
    assert coordinator.alarm_settings == {
        "units": "mmol",
        "thresholds_mgdl": SITE_THRESHOLDS,
        "enabled": {"urgent_low": True, "low": False, "high": True, "urgent_high": True},
    }

    result = await _form(hass, entry)
    for key in OVERRIDES:
        assert not _field(result, key).description
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 90, **OVERRIDES}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {
        "unrelated": True,
        CONF_SCAN_INTERVAL: 90,
        CONF_API_VERSION: "auto",
        CONF_SGV_HISTORY_DAYS: 1,
        **OVERRIDES,
    }
    coordinator = entry.runtime_data
    assert coordinator.update_interval.total_seconds() == 90
    assert coordinator.alarm_settings["thresholds_mgdl"] == {
        "urgent_low": 45, "low": 75, "high": 210.5, "urgent_high": 450
    }
    assert coordinator.alarm_settings["enabled"]["low"] is False
    assert coordinator.thresholds_mgdl == SITE_THRESHOLDS

    result = await _form(hass, entry)
    for key, value in OVERRIDES.items():
        assert _field(result, key).description["suggested_value"] == value
    update = {CONF_SCAN_INTERVAL: 90, **OVERRIDES}
    del update["alarm_urgent_high_mgdl"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], update)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "alarm_urgent_high_mgdl" not in entry.options
    assert entry.runtime_data.alarm_settings["thresholds_mgdl"] == {
        "urgent_low": 45, "low": 75, "high": 210.5, "urgent_high": 250
    }


async def test_options_validate_effective_order(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    form = await _form(hass, entry)
    for threshold in (190, 191):
        result = await hass.config_entries.options.async_configure(
            form["flow_id"], {CONF_SCAN_INTERVAL: 60, "alarm_low_mgdl": threshold}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "alarm_threshold_order"}
        assert not entry.options

    # Nightscout's two displayed thresholds can match after unit rounding.
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        {CONF_SCAN_INTERVAL: 60, "alarm_high_mgdl": 190, "alarm_urgent_high_mgdl": 190.1},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.alarm_settings["thresholds_mgdl"]["urgent_high"] == 190.1


@pytest.mark.parametrize(
    "metadata",
    [
        {"units": "mmol", "thresholds": STATUS["settings"]["thresholds"]},
        {**STATUS["settings"], "alarmLow": "false"},
        {**STATUS["settings"], "thresholds": []},
        {**STATUS["settings"], "thresholds": {**STATUS["settings"]["thresholds"], "bgLow": True}},
    ],
)
async def test_missing_or_invalid_metadata_does_not_supply_alarm_settings(
    hass, aioclient_mock, metadata
):
    entry = await _setup(hass, aioclient_mock, status={"settings": metadata})
    assert entry.runtime_data.alarm_settings is None
    thresholds = entry.runtime_data.thresholds_mgdl
    if metadata["thresholds"] == STATUS["settings"]["thresholds"]:
        assert thresholds == SITE_THRESHOLDS
    else:
        assert thresholds is None


@pytest.mark.parametrize("error", [NightscoutConnectionError, NightscoutAuthError])
async def test_refresh_site_changes_failure_and_recovery(hass, aioclient_mock, monkeypatch, error):
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    entry = await _setup(
        hass, aioclient_mock, options={"alarm_urgent_high_mgdl": 300}
    )
    coordinator = entry.runtime_data

    changed = deepcopy(STATUS)
    changed["settings"]["units"] = "mg/dl"
    changed["settings"]["alarmHigh"] = False
    changed["settings"]["thresholds"]["bgTargetTop"] = 200
    changed["settings"]["thresholds"]["bgHigh"] = 280
    conflicting = deepcopy(changed)
    conflicting["settings"]["thresholds"]["bgTargetTop"] = 320
    conflicting["settings"]["thresholds"]["bgHigh"] = 360

    async def fail_status():
        coordinator.client.set_uses_api_secret(True)
        raise error("Synthetic status failure")

    with patch.object(
        coordinator.client, "async_get_status", side_effect=[changed, conflicting, changed]
    ) as status:
        now += 299
        await coordinator.async_refresh()
        assert status.await_count == 0
        now += 1
        await coordinator.async_refresh()
        assert status.await_count == 1
        assert coordinator.alarm_settings["units"] == "mg/dl"
        assert coordinator.alarm_settings["enabled"]["high"] is False
        assert coordinator.alarm_settings["thresholds_mgdl"]["high"] == 200
        assert coordinator.alarm_settings["thresholds_mgdl"]["urgent_high"] == 300
        assert coordinator.thresholds_mgdl["urgent_high"] == 280

        now += 300
        await coordinator.async_refresh()
        assert coordinator.alarm_settings is None
        assert coordinator.thresholds_mgdl["urgent_high"] == 360

        now += 300
        await coordinator.async_refresh()
        assert status.await_count == 3

    with patch.object(coordinator.client, "async_get_status", side_effect=fail_status) as status:
        now += 300
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert coordinator.alarm_settings is None
        assert coordinator.thresholds_mgdl["urgent_high"] == 280
        assert not coordinator.client.uses_api_secret
        now += 60
        await coordinator.async_refresh()
        assert status.await_count == 1
        assert coordinator.alarm_settings is None

    with patch.object(coordinator.client, "async_get_status", return_value=changed):
        now += 240
        await coordinator.async_refresh()
    assert coordinator.alarm_settings["thresholds_mgdl"]["urgent_high"] == 300


async def test_alarm_threshold_override_all_16_presence_combinations(hass, aioclient_mock):
    """Exhaust all 2^4 = 16 override presence masks plus invalid-value and ordering fail-closed rules."""
    from itertools import product

    option_keys = (
        ("urgent_low", "alarm_urgent_low_mgdl", 45.0),
        ("low", "alarm_low_mgdl", 75.0),
        ("high", "alarm_high_mgdl", 210.5),
        ("urgent_high", "alarm_urgent_high_mgdl", 320.0),
    )
    entry = await _setup(hass, aioclient_mock)
    coordinator = entry.runtime_data

    for mask in product((False, True), repeat=4):
        options = {
            opt_key: opt_val
            for include, (_, opt_key, opt_val) in zip(mask, option_keys, strict=True)
            if include
        }
        hass.config_entries.async_update_entry(entry, options=options)
        expected = {
            key: (opt_val if include else SITE_THRESHOLDS[key])
            for include, (key, _, opt_val) in zip(mask, option_keys, strict=True)
        }
        assert coordinator.alarm_settings is not None, f"mask={mask}"
        assert coordinator.alarm_settings["thresholds_mgdl"] == expected, f"mask={mask}"
        assert coordinator.thresholds_mgdl == SITE_THRESHOLDS, "chart thresholds must never inherit local overrides"

    # Fail closed on every non-positive, boolean, non-finite, or string override.
    for bad in (0, -1, True, False, float("nan"), float("inf"), float("-inf"), "100"):
        hass.config_entries.async_update_entry(entry, options={"alarm_low_mgdl": bad})
        assert coordinator.alarm_settings is None, f"bad override {bad!r} must fail closed"

    # Fail closed on every adjacent threshold ordering violation (equal or inverted).
    for violation in (
        {"alarm_urgent_low_mgdl": 80},
        {"alarm_urgent_low_mgdl": 81},
        {"alarm_low_mgdl": 190},
        {"alarm_low_mgdl": 191},
        {"alarm_high_mgdl": 250},
        {"alarm_high_mgdl": 251},
    ):
        hass.config_entries.async_update_entry(entry, options=violation)
        assert coordinator.alarm_settings is None, f"ordering violation {violation!r} must fail closed"


async def test_timeago_edge_values_and_all_flag_combinations(hass, aioclient_mock):
    """Exhaust all 2^2 = 4 Time Ago flag combinations with stock JS fallback and fail-closed checks."""
    from itertools import product

    entry = await _setup(hass, aioclient_mock)
    coordinator = entry.runtime_data

    for warn_on, urgent_on in product((False, True), repeat=2):
        for warn_raw, warn_exp, urgent_raw, urgent_exp in (
            (None, 15.0, None, 30.0),
            (0, 15.0, 0, 30.0),
            (False, 15.0, "", 30.0),
            ("20", 20.0, "45", 45.0),
            ("bad", None, "NaN", None),
            (40, 40.0, 20, 20.0),
        ):
            coordinator.status = {
                "settings": {
                    **STATUS["settings"],
                    "alarmTimeagoWarn": warn_on,
                    "alarmTimeagoWarnMins": warn_raw,
                    "alarmTimeagoUrgent": urgent_on,
                    "alarmTimeagoUrgentMins": urgent_raw,
                }
            }
            assert coordinator.timeago_minutes == {
                "warn": warn_exp if warn_on else None,
                "urgent": urgent_exp if urgent_on else None,
            }

    # Missing or non-boolean Time Ago enable flags must fail closed.
    for bad_settings in (
        {"alarmTimeagoWarn": True},
        {"alarmTimeagoUrgent": True},
        {"alarmTimeagoWarn": "true", "alarmTimeagoUrgent": True},
        {"alarmTimeagoWarn": True, "alarmTimeagoUrgent": 1},
    ):
        coordinator.status = {"settings": {**STATUS["settings"], **bad_settings}}
        assert coordinator.timeago_minutes is None

