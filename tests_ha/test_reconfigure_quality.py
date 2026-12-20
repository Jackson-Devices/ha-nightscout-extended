"""Exercise credential reconfiguration through the Home Assistant entry flow."""

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.nightscout_extended.const import (
    CONF_API_VERSION,
    CONF_SCAN_INTERVAL,
    CONF_USE_API_SECRET,
    DOMAIN,
)

from signal_site import _mock_disabled_ages, _mock_v1_sgv

URL = "https://reconfigure.example.invalid"
STATUS = f"{URL}/api/v1/status.json"
READ_PROBE = f"{URL}/api/v2/properties/bgnow"
VALID_SECRET = "abc"
# Known SHA-1 test vector for the ASCII fixture above.
EXPECTED_SECRET_HEADER = "a9993e364706816aba3e25717850c26c9cd0d89d"


def _mock_legacy_setup_reads(aioclient_mock):
    aioclient_mock.get(STATUS, json={"settings": {"units": "mg/dl"}})
    aioclient_mock.get(f"{READ_PROBE},delta,direction,iob,cob,ar2,basal", json={})
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    _mock_disabled_ages(aioclient_mock, site_url=URL)
    _mock_v1_sgv(aioclient_mock, site_url=URL)


@pytest.mark.parametrize(
    ("old_credential", "old_uses_secret"),
    [
        pytest.param("fixture-old", False, id="changed"),
        pytest.param(VALID_SECRET, True, id="unchanged"),
    ],
)
@pytest.mark.parametrize(
    ("source", "step_id", "success_reason"),
    [
        pytest.param(config_entries.SOURCE_RECONFIGURE, "reconfigure", "reconfigure_successful", id="reconfigure"),
        pytest.param(config_entries.SOURCE_REAUTH, "reauth_confirm", "reauth_successful", id="reauth"),
    ],
)
async def test_credential_flow_validates_saved_site_then_reloads_once(
    hass, aioclient_mock, source, step_id, success_reason, old_credential, old_uses_secret,
):
    old_data = {CONF_URL: URL, CONF_API_KEY: old_credential, CONF_USE_API_SECRET: old_uses_secret}
    old_options = {CONF_API_VERSION: "v1", CONF_SCAN_INTERVAL: 90}
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="Saved site", data=old_data, options=old_options)
    entry.add_to_hass(hass)
    entry_id = entry.entry_id
    async def read_probe(method, url, _data):
        headers = aioclient_mock.mock_calls[-1][3] or {}
        authorized = url.query.get("token") == "fixture-old" or headers.get("api-secret") == EXPECTED_SECRET_HEADER
        return AiohttpClientMockResponse(method, url, status=200 if authorized else 401, json={})

    _mock_legacy_setup_reads(aioclient_mock)
    aioclient_mock.get(READ_PROBE, side_effect=read_probe)
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()
    old_coordinator = entry.runtime_data

    flow = hass.config_entries.flow
    form = await flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": entry_id},
        data=dict(entry.data) if source == config_entries.SOURCE_REAUTH else None,
    )
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == step_id
    assert form["description_placeholders"]["url"] == URL
    (marker,) = form["data_schema"].schema
    assert marker.schema == CONF_API_KEY
    assert not marker.description

    request_count = aioclient_mock.call_count
    with pytest.raises(InvalidData):
        await flow.async_configure(form["flow_id"], {CONF_URL: "https://another.example.invalid", CONF_API_KEY: "test"})
    assert aioclient_mock.call_count == request_count
    assert entry.data == old_data

    failed = await flow.async_configure(form["flow_id"], {CONF_API_KEY: "fixture-rejected"})
    assert failed["type"] is FlowResultType.FORM
    assert failed["step_id"] == step_id
    assert failed["errors"] == {"base": "invalid_auth"}
    assert entry.data == old_data
    assert entry.runtime_data is old_coordinator
    request_count = aioclient_mock.call_count

    result = await flow.async_configure(form["flow_id"], {CONF_API_KEY: VALID_SECRET})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == success_reason
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(entry_id) is entry
    assert entry.unique_id == URL
    assert entry.title == "Saved site"
    assert entry.data == {CONF_URL: URL, CONF_API_KEY: VALID_SECRET, CONF_USE_API_SECRET: True}
    assert entry.options == old_options
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data is not old_coordinator
    calls = aioclient_mock.mock_calls[request_count:]
    # One secret-mode validation succeeds after token mode fails. Setup then
    # uses the saved secret mode, so only two successful probes are expected.
    assert sum(
        url.path.endswith("/bgnow") and (headers or {}).get("api-secret") == EXPECTED_SECRET_HEADER
        for _method, url, _data, headers in calls
    ) == 2


async def test_reconfigure_can_clear_saved_credential_for_public_site(hass, aioclient_mock):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=URL,
        data={CONF_URL: URL, CONF_API_KEY: "fixture-old", CONF_USE_API_SECRET: True},
        options={CONF_API_VERSION: "v1"},
    )
    entry.add_to_hass(hass)
    _mock_legacy_setup_reads(aioclient_mock)
    aioclient_mock.get(READ_PROBE, json={})

    flow = hass.config_entries.flow
    form = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await flow.async_configure(form["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    assert entry.data == {CONF_URL: URL, CONF_API_KEY: None, CONF_USE_API_SECRET: False}
    assert entry.state is config_entries.ConfigEntryState.LOADED
