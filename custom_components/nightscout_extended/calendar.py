"""A calendar of Nightscout treatments: meals, doses, notes, and anything logged for a future time."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import CalendarReadError, Treatment
from .const import DOMAIN
from .coordinator import NightscoutConfigEntry, NightscoutCoordinator
from .entity import device_info

_LOGGER = logging.getLogger(__name__)
DEFAULT_LENGTH = timedelta(minutes=5)  # Give point treatments a visible length.


def to_event(t: Treatment) -> CalendarEvent:
    end = t.end_time if t.end_time and t.end_time > t.time else t.time + DEFAULT_LENGTH
    description = "\n".join(
        line for line in (t.notes, f"Entered by {t.entered_by}" if t.entered_by else None) if line
    ) or None
    return CalendarEvent(
        start=t.time, end=end, summary=t.summary, description=description, uid=t.uid
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NightscoutConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([NightscoutTreatmentsCalendar(entry.runtime_data)])


class NightscoutTreatmentsCalendar(CoordinatorEntity[NightscoutCoordinator], CalendarEntity):
    """Every treatment as an event. Use a calendar trigger to act on one, e.g. a planned meal."""

    _attr_has_entity_name = True
    _attr_translation_key = "treatments"

    def __init__(self, coordinator: NightscoutCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_treatments"
        self._attr_device_info = device_info(coordinator)

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.treatments_available

    @property
    def event(self) -> CalendarEvent | None:
        """The event happening now, or else the next one."""
        if not self.available:
            return None
        now = dt_util.utcnow()
        for t in self.coordinator.data.treatments:
            ev = to_event(t)
            if ev.end > now:
                return ev
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        try:
            treatments = await self.coordinator.client.async_get_calendar_treatments(start_date, end_date)
        except CalendarReadError as err:
            _LOGGER.warning("Nightscout calendar read failed (%s)", err.reason)
            raise HomeAssistantError(
                f"Nightscout calendar read failed ({err.reason})",
                translation_domain=DOMAIN,
                translation_key=err.reason,
            ) from None
        events = [to_event(t) for t in treatments]
        return [event for event in events if event.start < end_date and event.end > start_date]
