"""Protocol bounds, metadata safety, and mutation controls for Nightscout API and SGV reads."""

import asyncio
from datetime import datetime, timezone
import inspect
import textwrap
from time import time

import pytest

from .standalone_nightscout import api, sgv_source

BASE = 1_700_000_000_000
WHEN = datetime(2026, 1, 8, 12, 0, tzinfo=timezone.utc)


class _Reply:
    def __init__(self, status, body, *, headers=None):
        self.status = status
        self._body = body
        self.headers = headers

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def json(self, content_type=None):
        return self._body


class _Session:
    def __init__(self, reply):
        self._reply = reply

    def get(self, url, **kwargs):
        return self._reply


def _v3_client(reply):
    client = api.NightscoutClient(_Session(reply), "https://example.invalid", "fixture-token", api_version="v3")
    client._use_v3 = True
    client._bearer = api._Bearer("fixture-bearer", time() + 3600)
    return client


def _mutate(monkeypatch, module, owner, name, old, new):
    source = textwrap.dedent(inspect.getsource(getattr(owner, name)))
    assert source.count(old) == 1, f"Mutation anchor changed in {name}; review this control"
    namespace = {}
    exec(compile(source.replace(old, new), "<SGV mutation>", "exec"), vars(module), namespace)
    monkeypatch.setattr(owner, name, namespace[name])


def _history_row(key="sgv-1", modified=BASE + 5_000, sgv=112):
    return {
        "identifier": key,
        "date": BASE,
        "type": "sgv",
        "sgv": sgv,
        "srvModified": modified,
    }


@pytest.mark.parametrize(
    ("headers", "should_reconcile"),
    [
        pytest.param({"Nightscout-History-Incomplete": "true"}, True, id="header-true"),
        pytest.param({"nightscout-history-incomplete": " True "}, True, id="header-case-trimmed"),
        pytest.param({"Nightscout-History-Incomplete": "false"}, False, id="header-false"),
        pytest.param({}, False, id="header-absent"),
        pytest.param(None, False, id="headers-non-mapping"),
    ],
)
def test_v3_history_incomplete_header_triggers_reconciliation(headers, should_reconcile):
    body = {"status": 200, "result": [_history_row()]}
    client = _v3_client(_Reply(200, body, headers=headers))
    source = sgv_source.NightscoutSGVSource(client)

    if should_reconcile:
        with pytest.raises(sgv_source.SGVReconciliationRequired, match="incomplete SGV history"):
            asyncio.run(source.read_changes(BASE))
    else:
        changes, cursor = asyncio.run(source.read_changes(BASE))
        assert len(changes) == 1
        assert changes[0]["sgv"] == 112
        assert cursor == BASE + 5_000


def test_v3_history_incomplete_header_ignored_on_non_history_routes():
    body = {"status": 200, "result": []}
    client = _v3_client(_Reply(200, body, headers={"Nightscout-History-Incomplete": "true"}))
    assert asyncio.run(client._protected_v3("/api/v3/entries", {"limit": "10"})) == body


@pytest.mark.parametrize(
    "bad_value",
    [
        pytest.param(["Flat"], id="list"),
        pytest.param({"value": "Flat"}, id="dict"),
        pytest.param(123, id="int"),
        pytest.param(True, id="bool"),
        pytest.param("", id="empty-str"),
        pytest.param(None, id="none"),
    ],
)
def test_parse_properties_rejects_malformed_nonstring_metadata(bad_value):
    data = api.parse_properties(
        {
            "bgnow": {"last": 120, "mills": BASE},
            "direction": {"value": bad_value},
            "iob": {"iob": 1.2, "source": bad_value},
            "cob": {"cob": 15, "source": bad_value},
        },
        now=WHEN,
    )
    assert data.direction is None
    assert data.iob_source is None
    assert data.cob_source is None

    valid = api.parse_properties(
        {
            "bgnow": {"last": 120, "mills": BASE},
            "direction": {"value": "Flat"},
            "iob": {"iob": 1.2, "source": "OpenAPS"},
            "cob": {"cob": 15, "source": "Care Portal"},
        },
        now=WHEN,
    )
    assert (valid.direction, valid.iob_source, valid.cob_source) == ("Flat", "OpenAPS", "Care Portal")


def _incomplete_header_contract():
    body = {"status": 200, "result": [_history_row()]}
    client = _v3_client(_Reply(200, body, headers={"Nightscout-History-Incomplete": "true"}))
    source = sgv_source.NightscoutSGVSource(client)
    try:
        asyncio.run(source.read_changes(BASE))
    except sgv_source.SGVReconciliationRequired:
        return
    raise AssertionError("incomplete history page was silently accepted")


def _mbg_precedence_contract():
    assert api.raw_sgv_value({"sgv": 140, "mbg": 135}) is None, "mbg entry was treated as sgv"


def _v3_boundary_39_contract():
    data = api.NightscoutData()
    api._apply_v3_glucose(data, (WHEN, 39.0, "Flat"))
    assert (data.glucose, data.cgm_error_code) == (39.0, None), "39 mg/dL must remain numeric"


def _v3_boundary_38_contract():
    data = api.NightscoutData()
    api._apply_v3_glucose(data, (WHEN, 38.0, "Flat"))
    assert (data.glucose, data.cgm_error_code) == (None, 38), "38 must remain CGM error code"


def _direction_guard_contract():
    data = api.parse_properties({"direction": {"value": ["Flat"]}}, now=WHEN)
    assert data.direction is None, "non-string direction leaked into NightscoutData"


@pytest.mark.parametrize(
    ("owner", "name", "old", "new", "contract", "match"),
    [
        pytest.param(
            api.NightscoutClient,
            "_request",
            'if path.startswith(f"{_V3_ENTRIES}/history/") and _header_flag_true(',
            "if False and _header_flag_true(",
            _incomplete_header_contract,
            "incomplete history page was silently accepted",
            id="history-incomplete-header",
        ),
        pytest.param(
            api,
            "raw_sgv_value",
            'if _js_truthy(row.get("mbg")) or not _js_truthy(value):',
            "if not _js_truthy(value):",
            _mbg_precedence_contract,
            "mbg entry was treated as sgv",
            id="mbg-before-sgv",
        ),
        pytest.param(
            api,
            "_apply_v3_glucose",
            "data.glucose = glucose if glucose >= 39 else None",
            "data.glucose = glucose if glucose > 39 else None",
            _v3_boundary_39_contract,
            "39 mg/dL must remain numeric",
            id="v3-glucose-gt-39",
        ),
        pytest.param(
            api,
            "_apply_v3_glucose",
            "data.glucose = glucose if glucose >= 39 else None",
            "data.glucose = glucose if glucose >= 38 else None",
            _v3_boundary_38_contract,
            "38 must remain CGM error code",
            id="v3-glucose-ge-38",
        ),
        pytest.param(
            api,
            "parse_properties",
            'data.direction = _text(direction.get("value")) or None',
            'data.direction = direction.get("value") or None',
            _direction_guard_contract,
            "non-string direction leaked into NightscoutData",
            id="direction-text-guard",
        ),
    ],
)
def test_sgv_and_properties_mutation_controls(monkeypatch, owner, name, old, new, contract, match):
    contract()
    _mutate(monkeypatch, api, owner, name, old, new)
    with pytest.raises(AssertionError, match=match):
        contract()
