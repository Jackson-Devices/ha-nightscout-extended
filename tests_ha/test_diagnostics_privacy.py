"""Exercise the complete Home Assistant diagnostics download with synthetic site data."""

from datetime import datetime, timedelta, timezone
from http import HTTPStatus
import json

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.api import NightscoutData
from custom_components.nightscout_extended.const import CONF_API_VERSION, DOMAIN

from signal_site import PROPERTIES, PUMP_PROPERTY, TREATMENTS_V1, _mock_disabled_ages, _mock_v1_sgv


async def _load_site(hass, mocker, marker, amount, occurred, server_version):
    """Load an actual entry with distinct synthetic configuration and readings."""
    url = f"https://{marker}.example.invalid"
    mills = int(datetime.fromisoformat(occurred).timestamp() * 1000)
    mocker.get(f"{url}/api/v1/status.json", json={
        "version": server_version if isinstance(server_version, str) else "15.0.9",
        "settings": {
            "units": "MG/DL",
            "enable": ["pump", {"uploader": f"{marker}-plugin"}],
            "customTitle": f"{marker}-site-title",
            "thresholds": {"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": amount + 200},
            "baseURL": url,
        },
    })
    props = {
        "bgnow": {"last": amount, "mills": mills},
        "iob": {"iob": amount / 100, "source": f"{marker}-calculation-source"},
        "ar2": {"forecast": {"predicted": [{"mills": mills + 900_000, "mgdl": amount + 30}]}},
    }
    mocker.get(f"{url}/api/v2/properties/bgnow", json=props)
    mocker.get(f"{url}{PROPERTIES}", json=props)
    mocker.get(f"{url}{PUMP_PROPERTY}", json={
        "pump": {"device": f"{marker}-uploader", "clockMills": mills, "pump": {"reservoir": amount / 10}},
    })
    mocker.get(f"{url}{TREATMENTS_V1}", json=[{
        "_id": f"{marker}-treatment-id", "created_at": occurred, "eventType": f"{marker}-event",
        "carbs": amount + 10, "duration": f"{marker}-invalid-duration",
        "notes": f"{marker}-treatment-note", "enteredBy": f"{marker}-person",
    }, {"created_at": f"{marker}-invalid-timestamp"}])
    _mock_disabled_ages(mocker, site_url=url)
    _mock_v1_sgv(mocker, site_url=url)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{marker}-entry-title",
        unique_id=f"{marker}-entry-identity",
        data={CONF_URL: url, CONF_API_KEY: f"{marker}-credential", "new_entry_key": [marker]},
        options={
            CONF_API_VERSION: "v1", "alarm_low_mgdl": amount, "scan_interval": int(amount),
            "sgv_history_days": 1 if marker.endswith("alpha") else 2,
            "old_free_text": {"profile": [marker]},
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Keep the device registry's software version well-formed during entry setup.
    entry.runtime_data.status["version"] = server_version
    return entry


async def _download(client, entry):
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    assert response.status == HTTPStatus.OK
    assert response.headers["Content-Disposition"] == (
        f'attachment; filename="config_entry-{DOMAIN}-{entry.entry_id}.json"'
    )
    serialized = await response.text()
    return serialized, json.loads(serialized)


async def test_download_uses_closed_projection_for_equivalent_sites(hass, hass_client, aioclient_mock):
    # Use the same clock as Home Assistant's admin access token.
    now = datetime.now(timezone.utc).replace(microsecond=0)
    alpha_time = (now - timedelta(minutes=2)).isoformat()
    beta_time = (now - timedelta(minutes=4)).isoformat()
    cases = (
        ("privacy-synthetic-alpha", 111.625, alpha_time, {"credential": "privacy-synthetic-alpha"}),
        ("privacy-synthetic-beta", 132.875, beta_time, "817365.39.41"),
    )
    entries = [await _load_site(hass, aioclient_mock, *case) for case in cases]
    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()
    expected_issues = sorted((DOMAIN, f"malformed_treatments_{entry.entry_id}") for entry in entries)
    registry = ir.async_get(hass)
    for domain, issue_id in expected_issues:
        issue = registry.async_get_issue(domain, issue_id)
        assert issue is not None and issue.active
        assert issue.translation_key == "malformed_treatments"

    client = await hass_client()
    reports = []

    for entry, (marker, amount, occurred, version) in zip(entries, cases, strict=True):
        serialized, report = await _download(client, entry)
        for sentinel in (
            marker, occurred, str(amount), str(amount + 10), str(amount + 30), str(amount + 200),
            str(amount / 10), str(amount / 100), "new_entry_key", "old_free_text",
        ):
            assert sentinel not in serialized
        if isinstance(version, str):
            assert version not in serialized
        assert {"home_assistant", "integration_manifest", "setup_times", "custom_components"} <= report.keys()
        assert sorted((issue["domain"], issue["issue_id"]) for issue in report["issues"]) == expected_issues
        reports.append(report["data"])

    assert reports[0] == reports[1] == {
        "nightscout": {"status_present": True, "units_supported": True},
        "values_present": {
            "glucose": True, "glucose_time": True, "delta": False, "direction": False,
            "iob": True, "iob_source": True, "cob": False, "cob_source": False, "basal": False,
            "forecast": 1, "treatments": 1, "age_markers": True, "reservoir": True,
            "alarm_glucose": False, "alarm_glucose_time": False, "forecast_source_time": True,
            "cgm_error_code": False, "delta_display": False, "delta_recent_mean": False,
            "delta_previous_mean": False,
        },
        "treatment_issues": {"treatment_time_invalid": 1, "treatment_quantity_invalid": {"duration": 1}},
    }


@pytest.mark.parametrize(
    ("status", "data", "expected_status", "expected_issues"),
    [
        (None, None, False, {}),
        (["privacy-synthetic-malformed"], None, False, {}),
        ({"settings": ["privacy-synthetic-malformed"]}, NightscoutData(treatment_issues={
            "privacy-synthetic-malformed": 917653750201,
            "treatment_time_invalid": True,
            "treatment_quantity_invalid": {
                "privacy-synthetic-malformed": 917653750201, "carbs": -917653750201,
                "duration": {"private": 917653750201}, "durationInMilliseconds": 0, "endmills": 1.0, "insulin": 2,
            },
        }), True, {"treatment_quantity_invalid": {"insulin": 2}}),
        ({"settings": {"units": {"value": "privacy-synthetic-malformed"}}},
         NightscoutData(treatment_issues={"treatment_quantity_invalid": "privacy-synthetic-malformed"}),
         True, {}),
        ({}, NightscoutData(treatment_issues=["privacy-synthetic-malformed"]), False, {}),
    ],
)
async def test_download_handles_missing_and_malformed_diagnostics(
    hass, hass_client, aioclient_mock, status, data, expected_status, expected_issues,
):
    entry = await _load_site(
        hass, aioclient_mock, "privacy-synthetic-missing", 111.625, "2026-01-08T12:11:23+00:00", "15.0.9",
    )
    entry.runtime_data.status = status
    entry.runtime_data.data = data
    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()
    client = await hass_client()

    serialized, report = await _download(client, entry)

    assert "privacy-synthetic-malformed" not in serialized
    assert "917653750201" not in serialized
    exported = report["data"]
    assert exported["nightscout"] == {"status_present": expected_status, "units_supported": False}
    assert exported["treatment_issues"] == expected_issues
    if data is None:
        assert exported["values_present"] is None
    else:
        assert exported["values_present"]["forecast"] == exported["values_present"]["treatments"] == 0
        assert exported["values_present"]["glucose"] is False


async def test_download_for_entry_without_runtime_data(hass, hass_client, aioclient_mock):
    await _load_site(
        hass, aioclient_mock, "privacy-synthetic-active", 111.625, "2026-01-08T12:11:23+00:00", "15.0.9",
    )
    unloaded = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: "privacy-synthetic-unloaded"})
    unloaded.add_to_hass(hass)
    assert not hasattr(unloaded, "runtime_data")
    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()
    client = await hass_client()

    serialized, report = await _download(client, unloaded)

    assert "privacy-synthetic-unloaded" not in serialized
    assert report["data"] == {
        "nightscout": {"status_present": False, "units_supported": False},
        "values_present": None,
        "treatment_issues": {},
    }
