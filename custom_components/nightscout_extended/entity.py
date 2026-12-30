"""Common coordinator entity for Nightscout Extended platforms."""

from __future__ import annotations

from homeassistant.const import CONF_URL
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NightscoutCoordinator


class NightscoutEntity(CoordinatorEntity[NightscoutCoordinator]):
    """Attach a coordinator-backed entity to the configured Nightscout site."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: NightscoutCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        site_id = entry.unique_id or entry.entry_id
        self._attr_unique_id = f"{site_id}_{key}"
        raw_version = coordinator.status.get("version")
        sw_version = raw_version.strip() if isinstance(raw_version, str) and raw_version.strip() else None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, site_id)},
            name=entry.title,
            manufacturer="Nightscout",
            sw_version=sw_version,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=entry.data[CONF_URL],
        )
