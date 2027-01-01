"""Switch platform for Passable Smart Climate Engine."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_OUTAGE_ENABLED,
    DOMAIN,
    OUTAGE_SAVER_SWITCH_ENTITY_ID,
)
from .coordinator import SmartClimateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up switch entities for Passable Smart Climate Engine."""
    coordinator: SmartClimateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([PassableClimateGridOutageSaverSwitch(coordinator, entry)])


class PassableClimateGridOutageSaverSwitch(CoordinatorEntity[SmartClimateCoordinator], SwitchEntity):
    """Master toggle for native 3-tier Grid Outage Conservation."""

    def __init__(self, coordinator: SmartClimateCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"passable_climate_{entry.entry_id}_grid_outage_saver"
        self.entity_id = OUTAGE_SAVER_SWITCH_ENTITY_ID
        self._attr_name = "Grid Outage Saver"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_hub")},
            name="Passable Smart Climate Hub",
            manufacturer="Passable Systems",
            model="Smart Climate Engine Hub",
        )

    @property
    def is_on(self) -> bool:
        return self.coordinator.outage_enabled

    @property
    def icon(self) -> str:
        return "mdi:transmission-tower-off" if self.coordinator.is_outage_active else "mdi:transmission-tower"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.get_outage_snapshot()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_update_outage_options({CONF_OUTAGE_ENABLED: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_update_outage_options({CONF_OUTAGE_ENABLED: False})
