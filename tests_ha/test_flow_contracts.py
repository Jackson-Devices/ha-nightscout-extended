"""Exercise config, reauthentication, and options through Home Assistant flows."""

import hashlib

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.nightscout_extended.const import (
    CONF_API_VERSION,
    CONF_SCAN_INTERVAL,
    CONF_SGV_HISTORY_DAYS,
    CONF_USE_API_SECRET,
    DOMAIN,
)

from signal_site import _mock_disabled_ages, _mock_v1_sgv


URL = "https://flow.example.invalid"
STATUS_PATH = f"{URL}/api/v1/status.json"
READ_PROBE = f"{URL}/api/v2/properties/bgnow"
STATUS = {"settings": {"units": "mg/dl"}}
LOW_ALARM = "alarm_low_mgdl"


def _mock_setup_reads(aioclient_mock):
    """Provide the remaining legacy reads when HA loads an entry after the flow."""
    aioclient_mock.get(f"{READ_PROBE},delta,direction,iob,cob,ar2,basal", json={})
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    _mock_disabled_ages(aioclient_mock, site_url=URL)
    _mock_v1_sgv(aioclient_mock, site_url=URL)


def _marker(result, key):
    return next(marker for marker in result["data_schema"].schema if marker.schema == key)


@pytest.mark.parametrize(
    ("status", "body", "read_probe", "error"),
    [
        pytest.param(503, {}, False, "cannot_connect", id="site-outage"),
        pytest.param(200, {"settings": []}, False, "status_units_invalid", id="malformed-status"),
        pytest.param(200, {"settings": {"units": "unsupported"}}, True, "status_units_invalid", id="unknown-units"),
    ],
)
async def test_user_status_failures_keep_url_for_retry(hass, aioclient_mock, status, body, read_probe, error):
    aioclient_mock.get(STATUS_PATH, status=status, json=body)
    if read_probe:
        aioclient_mock.get(READ_PROBE, json={})

    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(form["flow_id"], {CONF_URL: URL})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert _marker(result, CONF_URL).description == {"suggested_value": URL}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_user_retries_invalid_url_and_prevents_normalized_duplicates(hass, aioclient_mock):
    aioclient_mock.get(STATUS_PATH, json=STATUS)
    aioclient_mock.get(READ_PROBE, json={})
    _mock_setup_reads(aioclient_mock)

    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(form["flow_id"], {CONF_URL: "https:///local"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_URL: "invalid_url"}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await flow.async_configure(form["flow_id"], {CONF_URL: f" {URL}/ "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "flow.example.invalid"
    assert entry.unique_id == URL
    assert entry.data == {CONF_URL: URL, CONF_API_KEY: None, CONF_USE_API_SECRET: False}
    assert entry.options.get("diagnostics_include_treatment_count", False) is False
    await hass.async_block_till_done()

    request_count = aioclient_mock.call_count
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(form["flow_id"], {CONF_URL: "FLOW.EXAMPLE.INVALID/"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert aioclient_mock.call_count == request_count


async def test_reauth_rejects_bad_key_then_updates_read_mode_and_keeps_options(hass, aioclient_mock):
    previous_data = {CONF_URL: URL, CONF_API_KEY: "fixture-revoked", CONF_USE_API_SECRET: False}
    previous_options = {CONF_API_VERSION: "v1", CONF_SCAN_INTERVAL: 90}
    entry = MockConfigEntry(domain=DOMAIN, title="Flow site", data=previous_data, options=previous_options)
    entry.add_to_hass(hass)
    replacement = "fixture-replacement"
    expected_secret = hashlib.sha1(replacement.encode()).hexdigest()

    async def read_probe(method, url, _data):
        # Legacy status is public, but data requires the API-secret mode.
        headers = aioclient_mock.mock_calls[-1][3]
        authorized = "token" not in url.query and (headers or {}).get("api-secret") == expected_secret
        return AiohttpClientMockResponse(method, url, status=200 if authorized else 401, json={})

    aioclient_mock.get(STATUS_PATH, json=STATUS)
    aioclient_mock.get(READ_PROBE, side_effect=read_probe)
    _mock_setup_reads(aioclient_mock)

    flow = hass.config_entries.flow
    form = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id}, data=dict(entry.data),
    )
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "reauth_confirm"
    assert form["description_placeholders"]["url"] == URL

    result = await flow.async_configure(form["flow_id"], {CONF_API_KEY: "fixture-denied"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data == previous_data

    result = await flow.async_configure(form["flow_id"], {CONF_API_KEY: replacement})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data == {CONF_URL: URL, CONF_API_KEY: replacement, CONF_USE_API_SECRET: True}
    assert entry.options == previous_options
    assert entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.parametrize("bad_threshold", [0, float("inf")], ids=["zero", "nonfinite"])
async def test_options_reject_invalid_values_then_save_without_site_metadata(hass, bad_threshold):
    previous_options = {
        CONF_API_VERSION: "v1", CONF_SCAN_INTERVAL: 90, CONF_SGV_HISTORY_DAYS: 2,
        LOW_ALARM: 75, "reservoir_uploader": True, "unrelated": "keep",
        "diagnostics_include_treatment_count": True,
    }
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: URL}, options=previous_options)
    entry.add_to_hass(hass)

    options = hass.config_entries.options
    form = await options.async_init(entry.entry_id)
    assert form["type"] is FlowResultType.FORM
    assert _marker(form, LOW_ALARM).description == {"suggested_value": 75}
    result = await options.async_configure(
        form["flow_id"], {
            CONF_SCAN_INTERVAL: 90, CONF_SGV_HISTORY_DAYS: 2.5, LOW_ALARM: bad_threshold,
            "diagnostics_include_treatment_count": False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_SGV_HISTORY_DAYS: "invalid_history_days", LOW_ALARM: "invalid_alarm_threshold",
    }
    assert entry.options == previous_options
    assert _marker(result, "diagnostics_include_treatment_count").description["suggested_value"] is False

    result = await options.async_configure(
        form["flow_id"], {CONF_SCAN_INTERVAL: 120, CONF_SGV_HISTORY_DAYS: 3, "alarm_high_mgdl": 181.059},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_API_VERSION: "v1", CONF_SCAN_INTERVAL: 120, CONF_SGV_HISTORY_DAYS: 3,
        "alarm_high_mgdl": 181.059, "unrelated": "keep",
        "diagnostics_include_treatment_count": True,
    }


@pytest.mark.parametrize(
    "bad_url",
    ["ftp://flow.example.invalid", "ws://flow.example.invalid", "file:///tmp/nightscout"],
    ids=["ftp", "ws", "file"],
)
async def test_user_rejects_non_http_url_schemes(hass, aioclient_mock, bad_url):
    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(form["flow_id"], {CONF_URL: bad_url})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_URL: "invalid_url"}
    assert not hass.config_entries.async_entries(DOMAIN)
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("custom_title", "expected_title"),
    [
        pytest.param("  My Nightscout  ", "My Nightscout", id="trimmed-string"),
        pytest.param("   ", "flow.example.invalid", id="blank-string"),
        pytest.param(123, "flow.example.invalid", id="int"),
        pytest.param(["NS"], "flow.example.invalid", id="list"),
        pytest.param(None, "flow.example.invalid", id="none"),
    ],
)
async def test_user_custom_title_validation_and_host_fallback(hass, aioclient_mock, custom_title, expected_title):
    aioclient_mock.get(STATUS_PATH, json={"settings": {"units": "mg/dl", "customTitle": custom_title}})
    aioclient_mock.get(READ_PROBE, json={})
    _mock_setup_reads(aioclient_mock)

    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(form["flow_id"], {CONF_URL: URL})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].title == expected_title
    await hass.async_block_till_done()

