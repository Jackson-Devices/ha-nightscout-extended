"""Mapping between the installed age sensors and stock Nightscout properties."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AgeSignal:
    key: str
    plugin: str


AGE_SIGNALS = (
    AgeSignal("insulin_age", "iage"),
    AgeSignal("cannula_age", "cage"),
    AgeSignal("sensor_age", "sage"),
    AgeSignal("pump_battery_age", "bage"),
)
