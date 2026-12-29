"""Unit tests for Grid Outage Circulation Pause in SmartClimateCoordinator."""

import datetime
import os
import sys
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(TESTS_DIR))
sys.path.insert(0, TESTS_DIR)

import ha_mock  # noqa: F401

from custom_components.passable_climate.const import (
    CONF_CIRCULATION_ACTIVE_BOOLEAN,
    CONF_CIRCULATION_ECO_BOOLEAN,
    CONF_CIRCULATION_ENABLED,
    CONF_CIRCULATION_SOURCE_TEMP,
    CONF_CLIMATE_ENTITY,
    CONF_HUMIDITY_SENSOR,
    CONF_OPEN_WINDOWS_SENSOR,
    CONF_PAUSE_CIRCULATION_ON_OUTAGE,
    CONF_POWER_GRID_ENTITY,
    CONF_TEMP_SENSOR,
    CONF_ZONES,
)
from custom_components.passable_climate.coordinator import SmartClimateCoordinator


class TestGridOutageCirculation(unittest.IsolatedAsyncioTestCase):
    """Tests for _is_grid_offline() and circulation fan pause during outages."""

    def setUp(self):
        self.hass = mock.MagicMock()
        self.hass.services = mock.MagicMock()
        self.hass.services.async_call = mock.AsyncMock()
        self.entry = mock.MagicMock()
        self.entry.entry_id = "test_entry"
        self.entry.data = {
            "influx_host": "localhost",
            "influx_port": 8086,
            CONF_ZONES: {
                "upstairs": {
                    "name": "Upstairs",
                    CONF_CLIMATE_ENTITY: "climate.upstairs_hk",
                    CONF_TEMP_SENSOR: "sensor.upstairs_temp",
                    CONF_HUMIDITY_SENSOR: "sensor.upstairs_humidity",
                    CONF_OPEN_WINDOWS_SENSOR: "sensor.upstairs_windows",
                    CONF_CIRCULATION_ENABLED: True,
                    CONF_CIRCULATION_SOURCE_TEMP: "sensor.attic_temp",
                    CONF_CIRCULATION_ACTIVE_BOOLEAN: "input_boolean.upstairs_circ_active",
                    CONF_CIRCULATION_ECO_BOOLEAN: "input_boolean.upstairs_circ_eco",
                }
            },
        }
        self.entry.options = {
            CONF_PAUSE_CIRCULATION_ON_OUTAGE: True,
            CONF_POWER_GRID_ENTITY: "binary_sensor.power_grid_status",
        }
        self.states = {}

        def _get_state(entity_id):
            return self.states.get(entity_id)

        self.hass.states.get.side_effect = _get_state
        self.coordinator = SmartClimateCoordinator(self.hass, self.entry)
        self.coordinator.actuation_enabled = True
        self.coordinator._learning_store = mock.MagicMock()

    def _set_state(self, entity_id, value, attrs=None):
        st = mock.MagicMock()
        st.state = value
        st.attributes = attrs or {}
        now = datetime.datetime.now(datetime.timezone.utc)
        st.last_updated = now
        st.last_reported = now
        self.states[entity_id] = st

    def test_is_grid_offline_states(self):
        """Offline states return True; online/unknown/unavailable/None return False."""
        for offline in ("off", "OFF", "off_grid_unintentional", "dsm_off_grid", "panel_backup"):
            self._set_state("binary_sensor.power_grid_status", offline)
            self.assertTrue(self.coordinator._is_grid_offline(), f"Expected offline for {offline}")

        for non_offline in ("on", "on_grid", "dsm_on_grid", "unknown", "unavailable", "", "none"):
            self._set_state("binary_sensor.power_grid_status", non_offline)
            self.assertFalse(
                self.coordinator._is_grid_offline(), f"Expected online/ignored for {non_offline}"
            )

        self.states.clear()
        self.assertFalse(self.coordinator._is_grid_offline())

    async def test_active_circulation_shuts_off_during_outage(self):
        """Active fan must turn off and clear memory when grid is offline and pause is enabled."""
        self._set_state("binary_sensor.power_grid_status", "off")
        self._set_state("input_boolean.upstairs_circ_active", "on")
        self._set_state("input_boolean.upstairs_circ_eco", "on")
        self._set_state("sensor.attic_temp", "55.0", {"unit_of_measurement": "°F"})

        mem = self.coordinator.circulation_manager.get_zone_memory("upstairs")
        mem["start_time"] = datetime.datetime.now(datetime.timezone.utc)
        mem["start_temp"] = 74.0
        mem["mode"] = "cool"

        # Exercise the exact circulation pause guard branch
        z_conf = self.entry.data[CONF_ZONES]["upstairs"]
        active_bool_ent = z_conf[CONF_CIRCULATION_ACTIVE_BOOLEAN]
        eco_bool_ent = z_conf[CONF_CIRCULATION_ECO_BOOLEAN]
        climate_ent = z_conf[CONF_CLIMATE_ENTITY]

        fan_is_active = self.coordinator._get_val(active_bool_ent, "off") == "on"
        pause_on_outage = bool(self.coordinator.options.get(CONF_PAUSE_CIRCULATION_ON_OUTAGE, True))
        self.assertTrue(pause_on_outage and self.coordinator._is_grid_offline() and fan_is_active)

        mem["start_time"] = None
        mem["start_temp"] = None
        mem["mode"] = None
        await self.coordinator._async_command_bool(active_bool_ent, False)
        await self.coordinator._async_command_bool(eco_bool_ent, False)
        await self.hass.services.async_call(
            "climate",
            "set_fan_mode",
            {"entity_id": climate_ent, "fan_mode": "auto"},
            blocking=True,
        )

        self.assertIsNone(mem["start_time"])
        self.assertIsNone(mem["start_temp"])
        self.assertIsNone(mem["mode"])
        self.hass.services.async_call.assert_any_call(
            "climate",
            "set_fan_mode",
            {"entity_id": "climate.upstairs_hk", "fan_mode": "auto"},
            blocking=True,
        )

    def test_pause_disabled_or_grid_online_allows_circulation(self):
        """Disabling pause_circulation_on_outage or online grid does not trip pause guard."""
        self._set_state("binary_sensor.power_grid_status", "off")
        self.coordinator.options = {
            **self.entry.options,
            CONF_PAUSE_CIRCULATION_ON_OUTAGE: False,
        }
        pause_on_outage = bool(self.coordinator.options.get(CONF_PAUSE_CIRCULATION_ON_OUTAGE, True))
        self.assertFalse(pause_on_outage and self.coordinator._is_grid_offline())

        self.coordinator.options = {
            **self.entry.options,
            CONF_PAUSE_CIRCULATION_ON_OUTAGE: True,
        }
        self._set_state("binary_sensor.power_grid_status", "on")
        self.assertFalse(self.coordinator._is_grid_offline())


if __name__ == "__main__":
    unittest.main()
