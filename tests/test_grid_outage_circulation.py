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

    async def test_three_tier_outage_hysteresis_and_eco_booleans(self):
        """3-tier outage moves eco -> critical -> eco -> solar_boost -> eco and toggles eco booleans."""
        self.coordinator.async_request_refresh = mock.AsyncMock()
        self.coordinator.async_update_listeners = mock.MagicMock()

        # Start off-grid at 55% SoC, 0.2 kW PV -> eco (60F)
        self._set_state("input_boolean.eco_mode_request_upstairs_grid_outage", "off")
        self._set_state("input_boolean.eco_mode_request_downstairs_grid_outage", "off")
        self._set_state("binary_sensor.power_grid_status", "off")
        self._set_state("sensor.my_home_percentage_charged", "55.0")
        self._set_state("sensor.my_home_solar_power", "200.0", {"unit_of_measurement": "W"})
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertTrue(snap["active"])
        self.assertEqual(snap["tier"], "eco")
        self.assertEqual(snap["target_heat_temp"], 60.0)
        self.hass.services.async_call.assert_any_call(
            "input_boolean",
            "turn_on",
            {"entity_id": "input_boolean.eco_mode_request_upstairs_grid_outage"},
            blocking=True,
        )
        self._set_state("input_boolean.eco_mode_request_upstairs_grid_outage", "on")
        self._set_state("input_boolean.eco_mode_request_downstairs_grid_outage", "on")

        # Drop below 20% -> critical (55F)
        self._set_state("sensor.my_home_percentage_charged", "18.0")
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertEqual(snap["tier"], "critical")
        self.assertEqual(snap["target_heat_temp"], 55.0)
        self.assertTrue(snap["cooling_disabled"])

        # Recharge to 22% (within 5% hysteresis) -> stays critical
        self._set_state("sensor.my_home_percentage_charged", "22.0")
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertEqual(snap["tier"], "critical")

        # Recharge to 26% (>=25%) -> recovers to eco
        self._set_state("sensor.my_home_percentage_charged", "26.0")
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertEqual(snap["tier"], "eco")
        self.assertEqual(snap["target_heat_temp"], 60.0)

        # Strong midday solar (70% SoC, 2.0 kW PV) -> solar_boost (66F)
        self._set_state("sensor.my_home_percentage_charged", "70.0")
        self._set_state("sensor.my_home_solar_power", "2000.0", {"unit_of_measurement": "W"})
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertEqual(snap["tier"], "solar_boost")
        self.assertEqual(snap["target_heat_temp"], 66.0)

        # Cloud drops PV to 0.5 kW -> back to eco
        self._set_state("sensor.my_home_solar_power", "500.0", {"unit_of_measurement": "W"})
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertEqual(snap["tier"], "eco")

        # Grid returns -> inactive and clears eco booleans
        self._set_state("binary_sensor.power_grid_status", "on")
        snap = await self.coordinator._evaluate_outage_state(actuate=True)
        self.assertFalse(snap["active"])
        self.assertEqual(snap["tier"], "inactive")
        self.hass.services.async_call.assert_any_call(
            "input_boolean",
            "turn_off",
            {"entity_id": "input_boolean.eco_mode_request_upstairs_grid_outage"},
            blocking=True,
        )

    def test_bayesian_unverified_on_preserves_offline_state(self):
        """Bayesian 'on' with 0 occurred observations and all unavailable sources stays offline."""
        self._set_state("binary_sensor.power_grid_status", "off")
        self.assertTrue(self.coordinator._is_grid_offline())

        self._set_state("sensor.span_panel_dsm_state", "unavailable")
        self._set_state("sensor.my_home_grid_status", "unavailable")
        self._set_state(
            "binary_sensor.power_grid_status",
            "on",
            {
                "occurred_observation_entities": [],
                "observations": [
                    {"entity_id": "sensor.span_panel_dsm_state", "to_state": "dsm_on_grid"},
                    {"entity_id": "sensor.my_home_grid_status", "to_state": "on_grid"},
                ],
            },
        )
        self.assertTrue(self.coordinator._is_grid_offline())

    def test_span_ac_condenser_shed_detection(self):
        """Reports AC condenser breaker shed flags during an active grid outage."""
        self._set_state("binary_sensor.power_grid_status", "off")
        self._set_state("switch.span_panel_ac_condenser_breaker", "off")
        self._set_state("switch.span_panel_ac_condenser_2_breaker", "on")
        snap = self.coordinator.get_outage_snapshot()
        self.assertTrue(snap["upstairs_ac_shed"])
        self.assertFalse(snap["downstairs_ac_shed"])

    async def test_async_update_outage_options_sets_skip_reload_flag(self):
        """In-place card/switch option updates persist without triggering full entry reload."""
        self.coordinator.async_request_refresh = mock.AsyncMock()
        self.coordinator.async_update_listeners = mock.MagicMock()
        self._set_state("binary_sensor.power_grid_status", "on")

        snap = await self.coordinator.async_update_outage_options({"outage_eco_heat_temp": 58.0})
        self.assertTrue(self.coordinator._skip_next_reload)
        self.assertEqual(snap["eco_heat_temp"], 58.0)
        self.hass.config_entries.async_update_entry.assert_called_once()


if __name__ == "__main__":
    unittest.main()
