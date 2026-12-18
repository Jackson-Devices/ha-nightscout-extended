"""AC-4 mutation controls: prove forbidden product changes fail the stock-derived contracts."""

import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import textwrap
from unittest.mock import AsyncMock

import pytest

from .standalone_nightscout import api


WHEN = datetime(2025, 1, 1, tzinfo=timezone.utc)


def _mutate(monkeypatch, owner, name, old, new):
    source = textwrap.dedent(inspect.getsource(getattr(owner, name)))
    assert source.count(old) == 1, "Mutation anchor changed; review this control"
    namespace = {}
    exec(compile(source.replace(old, new), "<AC-4 mutation>", "exec"), vars(api), namespace)
    monkeypatch.setattr(owner, name, namespace[name])


def _raw_units_contract():
    value = api.raw_sgv_value({"sgv": 10, "units": "mmol/L"})
    data = api.NightscoutData()
    api._apply_v3_glucose(data, (WHEN, value, "Flat"))
    assert (data.glucose, data.cgm_error_code, data.alarm_glucose) == (None, 10, 10), "units conversion"


def test_ac4_units_conversion_mutation_is_rejected(monkeypatch):
    _raw_units_contract()
    _mutate(monkeypatch, api, "raw_sgv_value", "return js_number(value)",
            'return js_number(value) * 18.0182 if row.get("units") == "mmol/L" else js_number(value)')
    with pytest.raises(AssertionError, match="units conversion"):
        _raw_units_contract()


def _legacy_current_contract(monkeypatch):
    client = api.NightscoutClient(None, "https://legacy.example.invalid", None, api_version="v1")
    props = {"bgnow": {"last": 153, "mills": int(WHEN.timestamp() * 1000), "mean": 153},
             "direction": {"value": "Flat"}}
    monkeypatch.setattr(client, "_get", AsyncMock(return_value=props))
    monkeypatch.setattr(client, "async_get_treatments", AsyncMock(return_value=[]))
    raw = AsyncMock(return_value=(WHEN + timedelta(minutes=1), 180.0, "TripleUp"))
    monkeypatch.setattr(client, "_v3_glucose", raw)
    data = asyncio.run(client.async_get_data())
    assert (data.glucose, data.glucose_time, data.direction, raw.await_count) == (
        153, WHEN, "Flat", 0,
    ), "raw overrides legacy properties"


def test_ac4_raw_over_legacy_mutation_is_rejected(monkeypatch):
    _legacy_current_contract(monkeypatch)
    _mutate(monkeypatch, api.NightscoutClient, "async_get_data", "if self._use_v3:", "if True:")
    with pytest.raises(AssertionError, match="raw overrides legacy properties"):
        _legacy_current_contract(monkeypatch)


def _number_contract():
    rows = [{"identifier": "fixture", "date": int(WHEN.timestamp() * 1000),
             "carbs": "0x1A", "insulin": "1_0"}]
    [treatment] = api._merge_v3_treatments(rows, WHEN - timedelta(seconds=1), WHEN + timedelta(seconds=1))
    assert (treatment.carbs, treatment.insulin) == (26, None), "Python float is not JavaScript Number"


def test_ac4_python_float_mutation_is_rejected(monkeypatch):
    _number_contract()
    # Keep the actual finite-number filter but bypass every JS-specific conversion rule.
    _mutate(monkeypatch, api, "js_number", 'if value is None:\n        return 0.0',
            'return _num(value)\n    if value is None:\n        return 0.0')
    with pytest.raises(AssertionError, match="Python float is not JavaScript Number"):
        _number_contract()
