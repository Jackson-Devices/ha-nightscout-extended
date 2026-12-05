"""Project site diagnostics to fields suitable for public issue attachments."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .api import NightscoutData
from .const import CONF_DIAGNOSTICS_INCLUDE_TREATMENT_COUNT
from .coordinator import NightscoutConfigEntry, status_units

_TREATMENT_QUANTITY_FIELDS = ("carbs", "insulin", "duration", "durationInMilliseconds", "endmills")


def _treatment_issue_counts(issues: object) -> dict[str, int | dict[str, int]]:
    """Keep counters from the parser for known reasons and fields."""
    counts: dict[str, int | dict[str, int]] = {}
    if not isinstance(issues, Mapping):
        return counts

    invalid_times = issues.get("treatment_time_invalid")
    if type(invalid_times) is int and invalid_times > 0:
        counts["treatment_time_invalid"] = invalid_times

    invalid_quantities = issues.get("treatment_quantity_invalid")
    if isinstance(invalid_quantities, Mapping):
        quantities = {}
        for field in _TREATMENT_QUANTITY_FIELDS:
            count = invalid_quantities.get(field)
            if type(count) is int and count > 0:
                quantities[field] = count
        if quantities:
            counts["treatment_quantity_invalid"] = quantities
    return counts


def _values_present(data: NightscoutData, *, include_treatment_count: bool) -> dict[str, bool | int]:
    """Describe known observations by presence or collection size."""
    return {
        "glucose": data.glucose is not None,
        "glucose_time": data.glucose_time is not None,
        "delta": data.delta is not None,
        "direction": data.direction is not None,
        "iob": data.iob is not None,
        "iob_source": data.iob_source is not None,
        "cob": data.cob is not None,
        "cob_source": data.cob_source is not None,
        "basal": data.basal is not None,
        "forecast": len(data.forecast),
        "treatments": len(data.treatments) if include_treatment_count else bool(data.treatments),
        "age_markers": data.age_markers is not None,
        "reservoir": data.reservoir is not None,
        "alarm_glucose": data.alarm_glucose is not None,
        "alarm_glucose_time": data.alarm_glucose_time is not None,
        "forecast_source_time": data.forecast_source_time is not None,
        "cgm_error_code": data.cgm_error_code is not None,
        "delta_display": data.delta_display is not None,
        "delta_recent_mean": data.delta_recent_mean is not None,
        "delta_previous_mean": data.delta_previous_mean is not None,
    }


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: NightscoutConfigEntry) -> dict[str, Any]:
    """Return the fixed integration payload used by Home Assistant's download."""
    coordinator = entry.runtime_data if hasattr(entry, "runtime_data") else None
    status = coordinator.status if coordinator is not None else None
    data = coordinator.data if coordinator is not None else None
    return {
        "nightscout": {
            "status_present": isinstance(status, Mapping) and bool(status),
            "units_supported": isinstance(status, Mapping) and status_units(status) is not None,
        },
        "values_present": (
            _values_present(
                data,
                include_treatment_count=entry.options.get(CONF_DIAGNOSTICS_INCLUDE_TREATMENT_COUNT) is True,
            )
            if isinstance(data, NightscoutData)
            else None
        ),
        "treatment_issues": _treatment_issue_counts(data.treatment_issues) if isinstance(data, NightscoutData) else {},
    }
