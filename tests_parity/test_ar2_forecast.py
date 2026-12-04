"""Exercise one loaded HA integration across an AR2 availability change in stock."""

from datetime import timedelta
from functools import partial

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.util.unit_conversion import BloodGlucoseConcentrationConverter

from . import test_version_parity as parity
from .version_stock import EPOCH, PROPERTIES, alternate_seed_rows, read_subject

stock_versions = parity.stock_versions
stock_reads = parity.stock_reads
stock_wire = parity.stock_wire


def _stock_predictions(properties):
    return ((properties.get("ar2") or {}).get("forecast") or {}).get("predicted") or []


async def test_stock_ar2_timestamps_clear_and_recover_in_loaded_ha(
    hass, stock, stock_versions, stock_wire, monkeypatch,
):
    contract, name, _, docs, alternate = stock_versions
    wire, _, _, _, fresh = stock_wire
    reader = await hass.async_add_executor_job(read_subject, stock, name, contract)
    stale = alternate[0]

    async with parity._integration(hass, reader, monkeypatch) as (entry, entities, _):
        def forecast_state(minutes):
            return parity._state(hass, entities, f"forecast_{minutes}")

        def assert_stock_forecast(properties):
            anchor = properties["bgnow"]["mills"]
            points = _stock_predictions(properties)
            assert len(points) >= 6
            for minutes in (15, 30):
                target = anchor + minutes * 60_000
                nearest = min(points, key=lambda point: abs(point["mills"] - target))
                assert nearest["mills"] == target + 2_000
                forecast = forecast_state(minutes)
                convert = BloodGlucoseConcentrationConverter.converter_factory(
                    parity.MGDL, forecast.attributes["unit_of_measurement"],
                )
                assert float(forecast.state) == pytest.approx(convert(nearest["mgdl"]))
                assert forecast.attributes["source_time"] == (EPOCH + timedelta(milliseconds=anchor)).isoformat()
                assert forecast.attributes["forecast_time"] == (
                    EPOCH + timedelta(milliseconds=nearest["mills"])
                ).isoformat()
            assert forecast_state(30).attributes["forecast"] == [
                {"time": (EPOCH + timedelta(milliseconds=p["mills"])).isoformat(), "mgdl": round(p["mgdl"])}
                for p in points
            ]

        async def refresh_forecast():
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            assert entry.runtime_data.last_update_success

        assert_stock_forecast(fresh)
        replacement = alternate_seed_rows(stock, "entries", docs["entries"], [stale])
        await hass.async_add_executor_job(replacement.__enter__)
        try:
            await hass.async_add_executor_job(partial(parity._await_reading, stale, reader, usable=True))
            without_ar2 = await hass.async_add_executor_job(lambda: wire.exchange(PROPERTIES, subject=reader))
            assert not _stock_predictions(without_ar2)
            await refresh_forecast()
            for minutes in (15, 30):
                forecast = forecast_state(minutes)
                assert forecast.state == STATE_UNKNOWN
                assert forecast.attributes["forecast_time"] is None
            assert forecast_state(30).attributes["forecast"] == []
        finally:
            await hass.async_add_executor_job(replacement.__exit__, None, None, None)
            await hass.async_add_executor_job(
                partial(parity._await_reading, docs["entries"][-1], reader, usable=True),
            )

        restored = await hass.async_add_executor_job(lambda: wire.exchange(PROPERTIES, subject=reader))
        await refresh_forecast()
        assert_stock_forecast(restored)
