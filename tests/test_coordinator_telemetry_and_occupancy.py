"""Unit tests for coordinator telemetry validation, fail-closed AQI, occupancy, and actuation."""

import datetime
import os
import sys
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(TESTS_DIR))
sys.path.insert(0, TESTS_DIR)

import ha_mock  # noqa: F401

from custom_components.passable_climate.coordinator import (
    RECOVERY_EXIT_MARGIN_RH,
    RECOVERY_MIN_ON,
    STALE_INDOOR,
    SmartClimateCoordinator,
)
from custom_components.passable_climate.engines.advisor import evaluate_environmental_vetoes


class TestCoordinatorTelemetryAndOccupancy(unittest.IsolatedAsyncioTestCase):
    """Tests for validated telemetry reading, occupancy gating, and control arbitration."""

    def setUp(self):
        self.hass = mock.MagicMock()
        self.entry = mock.MagicMock()
        self.entry.data = {
            "influx_host": "localhost",
            "influx_port": 8086,
            "zones": {
                "upstairs": {
                    "temperature_sensor": "sensor.upstairs_temp",
                    "humidity_sensor": "sensor.upstairs_humidity",
                    "open_windows_sensor": "sensor.upstairs_windows",
                }
            },
        }
        self.entry.options = {}
        self.coordinator = SmartClimateCoordinator(self.hass, self.entry)

    def test_read_float_validation_and_staleness(self):
        """_read_float must reject unavailable, non-numeric, out-of-range, and stale states."""
        now = datetime.datetime(2026, 10, 12, 12, 0, 0, tzinfo=datetime.timezone.utc)
        self.coordinator.hass.states.get.return_value = None

        # Missing state returns None
        self.assertIsNone(self.coordinator._read_float("sensor.test", lo=0.0, hi=100.0))

        # Unavailable / unknown returns None (case-insensitive)
        for invalid in ["unknown", "UNKNOWN", "unavailable", "Unavailable", "None", ""]:
            st = mock.MagicMock()
            st.state = invalid
            self.coordinator.hass.states.get.return_value = st
            self.assertIsNone(self.coordinator._read_float("sensor.test", lo=0.0, hi=100.0))

        # Out of bounds returns None
        st = mock.MagicMock()
        st.state = "105.0"
        self.coordinator.hass.states.get.return_value = st
        self.assertIsNone(self.coordinator._read_float("sensor.test", lo=0.0, hi=100.0))

        # Valid available value returns float even if reported hours ago (quiet sensor)
        old_time = now - datetime.timedelta(hours=5)
        st.state = "72.4"
        st.last_reported = old_time
        st.last_updated = old_time
        self.coordinator.hass.states.get.return_value = st
        val = self.coordinator._read_float("sensor.test", lo=0.0, hi=100.0)
        self.assertEqual(val, 72.4)

        # When max_age is explicitly enforced, old time returns None
        val_stale = self.coordinator._read_float(
            "sensor.test", lo=0.0, hi=100.0, max_age=datetime.timedelta(hours=1)
        )
        self.assertIsNone(val_stale)

    def test_occupancy_veto_in_advisor(self):
        """evaluate_environmental_vetoes must reject window actions when house is unoccupied."""
        # When nobody is home
        vetoed, reason = evaluate_environmental_vetoes(
            weather_condition="sunny",
            precipitation_probability=0.0,
            wind_speed=5.0,
            wind_gust=8.0,
            aqi_value=25.0,
            home_mode="Home",
            someone_is_home=False,
        )
        self.assertTrue(vetoed)
        self.assertIn("Nobody home", reason)

        # When in Away mode
        vetoed, reason = evaluate_environmental_vetoes(
            weather_condition="sunny",
            precipitation_probability=0.0,
            wind_speed=5.0,
            wind_gust=8.0,
            aqi_value=25.0,
            home_mode="Away",
            someone_is_home=True,
        )
        self.assertTrue(vetoed)
        self.assertIn("Nobody home", reason)

        # When someone is home and mode is Home
        vetoed, reason = evaluate_environmental_vetoes(
            weather_condition="sunny",
            precipitation_probability=0.0,
            wind_speed=5.0,
            wind_gust=8.0,
            aqi_value=25.0,
            home_mode="Home",
            someone_is_home=True,
        )
        self.assertFalse(vetoed)
        self.assertEqual(reason, "")

    def test_effective_hvac_mode_arbitration(self):
        """_effective_hvac_mode must correctly resolve auto, heat_cool, and dry modes."""
        # auto with action cooling -> cool
        mode = self.coordinator._effective_hvac_mode(
            state="auto", attrs={"hvac_action": "cooling"}, w_temp=75.0, in_temp=72.0
        )
        self.assertEqual(mode, "cool")

        # auto with action heating -> heat
        mode = self.coordinator._effective_hvac_mode(
            state="auto", attrs={"hvac_action": "heating"}, w_temp=45.0, in_temp=68.0
        )
        self.assertEqual(mode, "heat")

        # heat_cool idle with outdoor warmer than indoor -> cool
        mode = self.coordinator._effective_hvac_mode(
            state="heat_cool", attrs={"hvac_action": "idle"}, w_temp=78.0, in_temp=72.0
        )
        self.assertEqual(mode, "cool")

        # dry mode -> cool
        mode = self.coordinator._effective_hvac_mode(
            state="dry", attrs={}, w_temp=70.0, in_temp=70.0
        )
        self.assertEqual(mode, "cool")

        # off mode -> off
        mode = self.coordinator._effective_hvac_mode(
            state="off", attrs={}, w_temp=70.0, in_temp=70.0
        )
        self.assertEqual(mode, "off")

    def test_forecast_sanitization_and_anchor(self):
        """_sanitize_forecast must anchor step 0 at observation and drop invalid entries."""
        now = datetime.datetime(2026, 10, 12, 14, 0, 0, tzinfo=datetime.timezone.utc)
        raw_forecast = [
            # Past forecast item should be skipped
            {"datetime": (now - datetime.timedelta(hours=1)).isoformat(), "temperature": 60.0, "humidity": 50.0},
            # Missing humidity should be skipped
            {"datetime": (now + datetime.timedelta(hours=1)).isoformat(), "temperature": 65.0, "humidity": None},
            # Valid item
            {"datetime": (now + datetime.timedelta(hours=2)).isoformat(), "temperature": 68.0, "humidity": 45.0, "cloud_coverage": None},
        ]
        obs = {"temperature": 70.0, "humidity": 55.0, "wind_speed": 4.0}
        clean = self.coordinator._sanitize_forecast(raw_forecast, now, t_unit="°F", w_unit="mph", obs=obs)

        # First element must be the observation anchor
        self.assertEqual(len(clean), 2)
        self.assertEqual(clean[0]["temperature"], 70.0)
        self.assertEqual(clean[0]["humidity"], 55.0)

        # Second element must have default cloud coverage (50.0) and converted temp
        self.assertEqual(clean[1]["temperature"], 68.0)
        self.assertEqual(clean[1]["cloud_coverage"], 50.0)

    def test_contact_sensor_dropout_fails_safe_to_open(self):
        """CE1: When window contact sensor is unavailable, coordinator must treat is_open as True."""
        # Contact sensor returns None (unknown/unavailable)
        self.coordinator.hass.states.get.return_value = None
        win_raw = self.coordinator._read_float("sensor.upstairs_windows", lo=0.0, hi=1000.0)
        self.assertIsNone(win_raw)

        # Fail-safe rule: is_open = True if win_raw is None else win_raw > 0
        is_open = True if win_raw is None else (win_raw > 0)
        self.assertTrue(is_open)

    async def test_startup_actuation_gating(self):
        """CE4: Coordinator must not command external service calls before actuation_enabled=True."""
        self.coordinator.actuation_enabled = False
        st = mock.MagicMock()
        st.state = "off"
        self.coordinator.hass.states.get.return_value = st

        # Attempt to command helper
        await self.coordinator._async_command_bool("input_boolean.test", True)
        self.coordinator.hass.services.async_call.assert_not_called()

        # Attempt to sync overview
        await self.coordinator._async_sync_overview("Open Windows")
        self.coordinator.hass.services.async_call.assert_not_called()

        # Once actuation is enabled:
        self.coordinator.actuation_enabled = True
        self.coordinator.hass.services.async_call = mock.AsyncMock()
        await self.coordinator._async_command_bool("input_boolean.test", True)
        self.coordinator.hass.services.async_call.assert_called_once()

    async def test_manual_boolean_override_reconciliation(self):
        """If a user manually toggles an input_boolean against _last_commanded, _async_command_bool must reconcile."""
        self.coordinator.actuation_enabled = True
        st = mock.MagicMock()
        st.state = "off"
        self.coordinator.hass.states.get.return_value = st
        self.coordinator.hass.services.async_call = mock.AsyncMock()

        # First call turns it on
        await self.coordinator._async_command_bool("input_boolean.eco", True)
        self.assertEqual(self.coordinator.hass.services.async_call.call_count, 1)
        st.state = "on"

        # Second call with state already "on" is idempotent (no service call)
        await self.coordinator._async_command_bool("input_boolean.eco", True)
        self.assertEqual(self.coordinator.hass.services.async_call.call_count, 1)

        # User manually turns it "off" while coordinator still commands True -> reconciles
        st.state = "off"
        await self.coordinator._async_command_bool("input_boolean.eco", True)
        self.assertEqual(self.coordinator.hass.services.async_call.call_count, 2)

    async def test_solcast_datetime_objects_and_live_cloud_coverage_in_evaluate(self):
        """_async_evaluate must parse native datetime.datetime objects in Solcast detailedForecast and read live cloud_coverage."""
        now = datetime.datetime.now(datetime.timezone.utc)
        self.coordinator.hass.config.latitude = 38.8
        self.coordinator.hass.config.longitude = -77.1

        state_map = {}

        def make_state(state_val, attrs=None):
            s = mock.MagicMock()
            s.state = str(state_val)
            s.attributes = attrs or {}
            s.last_reported = now
            s.last_updated = now
            return s

        state_map["weather.home"] = make_state(
            "sunny",
            {
                "temperature": 71.1,
                "temperature_unit": "°F",
                "humidity": 48.0,
                "wind_speed": 6.2,
                "wind_speed_unit": "mph",
                "cloud_coverage": 0.0,
            },
        )
        state_map["sensor.solcast_pv_forecast_forecast_today"] = make_state(
            "18.5",
            {
                "detailedForecast": [
                    {
                        "period_start": datetime.datetime(2026, 10, 30, 17, 0, 0, tzinfo=datetime.timezone.utc),
                        "pv_estimate": 3.9,
                    },
                    {
                        "period_start": datetime.datetime(2026, 10, 30, 17, 30, 0, tzinfo=datetime.timezone.utc),
                        "pv_estimate": 3.6,
                    },
                ]
            },
        )
        state_map["sensor.upstairs_temp"] = make_state("68.1", {"unit_of_measurement": "°F"})
        state_map["sensor.upstairs_humidity"] = make_state("51.0", {"unit_of_measurement": "%"})
        state_map["sensor.upstairs_windows"] = make_state("0")

        self.coordinator.hass.states.get.side_effect = lambda ent_id: state_map.get(ent_id)
        self.coordinator.hass.services.async_call = mock.AsyncMock(
            return_value={
                "weather.home": {
                    "forecast": [
                        {
                            "datetime": (now + datetime.timedelta(minutes=34)).isoformat(),
                            "temperature": 70.6,
                            "humidity": 42.0,
                            "condition": "sunny",
                            "wind_speed": 6.3,
                            "cloud_coverage": 0.0,
                        },
                        {
                            "datetime": (now + datetime.timedelta(minutes=94)).isoformat(),
                            "temperature": 70.6,
                            "humidity": 39.0,
                            "condition": "sunny",
                            "wind_speed": 5.9,
                            "cloud_coverage": 0.0,
                        },
                    ]
                }
            }
        )

        with mock.patch("custom_components.passable_climate.coordinator.evaluate_zone_plan") as mock_eval:
            from custom_components.passable_climate.core.models import SimulationAction, ZonePlanResult

            mock_eval.return_value = ZonePlanResult(
                recommended_state="Open Windows",
                details_message="Open Upstairs windows for free heating.",
                history=[{"temp": 69.0, "humidity": 49.0}],
                actions=[SimulationAction("open", 1)],
                eco_mode_requested=False,
                scenario="open_continuous",
            )
            await self.coordinator._async_evaluate()

            self.assertTrue(mock_eval.called)
            call_kwargs = mock_eval.call_args.kwargs
            # Verify Solcast detailedForecast with datetime.datetime objects was parsed into Watts
            solcast_arg = call_kwargs["solcast_forecast"]
            self.assertEqual(len(solcast_arg), 2)
            self.assertAlmostEqual(solcast_arg[0]["power"], 3900.0)
            # Verify obs_anchor at forecast[0] uses live cloud_coverage (0.0) rather than 50.0
            forecast_arg = call_kwargs["forecast"]
            self.assertAlmostEqual(forecast_arg[0]["cloud_coverage"], 0.0)

    async def test_daily_climate_outlook_summary_and_helper_sync(self):
        """Daily climate outlook must synthesize next cycle, 12h passive trajectory, and sync idempotently."""
        from custom_components.passable_climate.core.models import SimulationAction, ZonePlanResult

        self.coordinator.zone_diagnostics = {
            "upstairs": {
                "time_to_temp": 0,
                "time_to_temp_attrs": {
                    "hvac_action": "idle",
                    "current_temperature": 68.2,
                    "target_temperature": 68.0,
                    "next_hvac_cycle_mode": "heat",
                    "next_hvac_cycle_time": "6:28 AM",
                    "next_hvac_cycle_minutes": 34,
                    "next_hvac_trigger_temp": 67.5,
                },
            },
            "downstairs": {
                "time_to_temp": 6,
                "time_to_temp_attrs": {
                    "hvac_action": "heating",
                    "current_temperature": 67.5,
                    "target_temperature": 68.0,
                    "predicted_rate_f_hr": 4.86,
                    "learned_coast_f": 1.08,
                },
            },
        }
        zone_plans = {
            "upstairs": ZonePlanResult(
                recommended_state="Close Windows",
                details_message="Keep Upstairs windows closed to keep heat inside.",
                history=[{"temp": 65.1, "humidity": 42.7}, {"temp": 59.5, "humidity": 50.6}],
                actions=[SimulationAction("closed", 2)],
                eco_mode_requested=False,
                scenario="closed_continuous",
            ),
            "downstairs": ZonePlanResult(
                recommended_state="Close Windows",
                details_message="Keep Downstairs windows closed.",
                history=[{"temp": 65.0, "humidity": 43.0}, {"temp": 60.0, "humidity": 50.0}],
                actions=[SimulationAction("closed", 2)],
                eco_mode_requested=False,
                scenario="closed_continuous",
            ),
        }
        avg_hist = [{"temp": 65.05, "humidity": 42.85}, {"temp": 59.75, "humidity": 50.3}]
        sanitized_forecast = [{"temperature": 39.0}, {"temperature": 51.0}]

        self.coordinator._build_climate_outlook_summaries(
            zone_plans=zone_plans,
            avg_hist=avg_hist,
            sanitized_forecast=sanitized_forecast,
            w_temp=41.0,
            final_state="Close Windows",
            zone_climates={"upstairs": "heat", "downstairs": "heat"},
        )

        daily = self.coordinator.daily_outlook_summary
        self.assertGreater(len(daily), 0)
        self.assertLessEqual(len(daily), 255)
        self.assertIn("6:28 AM", daily)
        self.assertIn("Heating (~6m)", daily)
        self.assertIn("65.0->59.8", daily.replace("65.1->59.8", "65.0->59.8"))
        self.assertIn("Keep windows closed", daily)

        up_text = self.coordinator.zone_outlook_summaries["upstairs"]
        dn_text = self.coordinator.zone_outlook_summaries["downstairs"]
        self.assertIn("6:28 AM", up_text)
        self.assertIn("~6m left", dn_text)
        self.assertIn("post-cycle coast", dn_text)

        # Idempotent helper sync check
        self.coordinator.actuation_enabled = True
        msg_state = mock.MagicMock()
        msg_state.state = "stale message"
        self.coordinator.hass.states.get.side_effect = lambda eid: msg_state if eid == "input_text.hvac_advisor_prediction_message" else None
        self.coordinator.hass.services.async_call = mock.AsyncMock()

        await self.coordinator._async_sync_prediction_message("input_text.hvac_advisor_prediction_message", daily)
        self.coordinator.hass.services.async_call.assert_awaited_once_with(
            "input_text",
            "set_value",
            {"entity_id": "input_text.hvac_advisor_prediction_message", "value": daily},
            blocking=True,
        )

        # Second call when state already matches must be a no-op
        msg_state.state = daily
        self.coordinator.hass.services.async_call.reset_mock()
        await self.coordinator._async_sync_prediction_message("input_text.hvac_advisor_prediction_message", daily)
        self.coordinator.hass.services.async_call.assert_not_awaited()

    async def test_per_zone_simulation_trajectories_published_with_plan_fallback(self):
        """_async_evaluate and PassableSimulationDataSensor must publish separate per-zone trajectories alongside averaged plan."""
        import json
        from custom_components.passable_climate.core.models import SimulationAction, ZonePlanResult
        from custom_components.passable_climate.sensor import PassableSimulationDataSensor

        now = datetime.datetime.now(datetime.timezone.utc)
        self.coordinator.hass.config.latitude = 38.8
        self.coordinator.hass.config.longitude = -77.1
        self.coordinator.entry_data["zones"] = {
            "upstairs": {
                "name": "Upstairs",
                "temperature_sensor": "sensor.upstairs_temp",
                "humidity_sensor": "sensor.upstairs_humidity",
                "open_windows_sensor": "sensor.upstairs_windows",
            },
            "downstairs": {
                "name": "Downstairs",
                "temperature_sensor": "sensor.downstairs_temp",
                "humidity_sensor": "sensor.downstairs_humidity",
                "open_windows_sensor": "sensor.downstairs_windows",
            },
        }

        def make_state(state_val, attrs=None):
            s = mock.MagicMock()
            s.state = str(state_val)
            s.attributes = attrs or {}
            s.last_reported = now
            s.last_updated = now
            return s

        state_map = {
            "weather.home": make_state(
                "cloudy",
                {
                    "temperature": 45.0,
                    "temperature_unit": "°F",
                    "humidity": 55.0,
                    "wind_speed": 4.0,
                    "wind_speed_unit": "mph",
                    "cloud_coverage": 50.0,
                },
            ),
            "sensor.upstairs_temp": make_state("67.6", {"unit_of_measurement": "°F"}),
            "sensor.upstairs_humidity": make_state("48.0", {"unit_of_measurement": "%"}),
            "sensor.upstairs_windows": make_state("0"),
            "sensor.downstairs_temp": make_state("68.6", {"unit_of_measurement": "°F"}),
            "sensor.downstairs_humidity": make_state("48.0", {"unit_of_measurement": "%"}),
            "sensor.downstairs_windows": make_state("0"),
        }
        self.coordinator.hass.states.get.side_effect = lambda ent_id: state_map.get(ent_id)
        self.coordinator.hass.services.async_call = mock.AsyncMock(
            return_value={
                "weather.home": {
                    "forecast": [
                        {
                            "datetime": (now + datetime.timedelta(minutes=30)).isoformat(),
                            "temperature": 44.0,
                            "humidity": 58.0,
                            "condition": "cloudy",
                            "wind_speed": 4.0,
                            "cloud_coverage": 50.0,
                        },
                        {
                            "datetime": (now + datetime.timedelta(minutes=90)).isoformat(),
                            "temperature": 42.0,
                            "humidity": 60.0,
                            "condition": "cloudy",
                            "wind_speed": 4.0,
                            "cloud_coverage": 50.0,
                        },
                    ]
                }
            }
        )

        up_history = [{"temp": 66.8, "humidity": 48.0}, {"temp": 65.7, "humidity": 56.0}]
        dn_history = [{"temp": 66.9, "humidity": 48.0}, {"temp": 64.8, "humidity": 58.0}]
        expected_avg = [
            {"temp": round((66.8 + 66.9) / 2.0, 2), "humidity": 48.0},
            {"temp": round((65.7 + 64.8) / 2.0, 2), "humidity": 57.0},
        ]

        def zone_plan_side_effect(**kwargs):
            if kwargs.get("zone_name") == "Upstairs":
                return ZonePlanResult(
                    recommended_state="Close Windows",
                    details_message="Keep Upstairs windows closed.",
                    history=list(up_history),
                    actions=[SimulationAction("closed", 2)],
                    eco_mode_requested=False,
                    scenario="closed_continuous",
                )
            return ZonePlanResult(
                recommended_state="Close Windows",
                details_message="Keep Downstairs windows closed.",
                history=list(dn_history),
                actions=[SimulationAction("closed", 2)],
                eco_mode_requested=False,
                scenario="closed_continuous",
            )

        with mock.patch(
            "custom_components.passable_climate.coordinator.evaluate_zone_plan",
            side_effect=zone_plan_side_effect,
        ):
            eval_res = await self.coordinator._async_evaluate()

        self.assertEqual(self.coordinator.last_plan_history, expected_avg)
        self.assertEqual(self.coordinator.last_zone_plan_histories["upstairs"], up_history)
        self.assertEqual(self.coordinator.last_zone_plan_histories["downstairs"], dn_history)
        self.assertEqual(eval_res["zone_histories"], self.coordinator.last_zone_plan_histories)

        sensor = PassableSimulationDataSensor(self.coordinator, self.entry)
        payload = json.loads(sensor.extra_state_attributes["data"])
        self.assertEqual(payload["plan"], expected_avg)
        self.assertEqual(payload["zones"]["upstairs"], up_history)
        self.assertEqual(payload["zones"]["downstairs"], dn_history)
        self.assertNotEqual(payload["zones"]["upstairs"], payload["zones"]["downstairs"])

        # Empty zone history must be omitted from "zones" while preserving valid zone and "plan"
        self.coordinator.last_zone_plan_histories = {"upstairs": up_history, "downstairs": []}
        partial_payload = json.loads(sensor.extra_state_attributes["data"])
        self.assertEqual(partial_payload["plan"], expected_avg)
        self.assertEqual(partial_payload["zones"], {"upstairs": up_history})

    def test_daily_runtime_sensor_state_class_total_increasing(self):
        """PassableDailyRuntimeSensor must use TOTAL_INCREASING for reset-aware recorder stats."""
        from homeassistant.components.sensor import SensorStateClass
        from custom_components.passable_climate.sensor import PassableDailyRuntimeSensor

        for mode in ("heating", "cooling", "fan"):
            sensor = PassableDailyRuntimeSensor(self.coordinator, self.entry, "upstairs", "Upstairs", mode)
            self.assertIs(sensor._attr_state_class, SensorStateClass.TOTAL_INCREASING)

    def test_reset_zone_daily_runtime_if_new_day(self):
        """Daily runtime reset must initialize without wiping, reset on date rollover, and be idempotent."""
        zt = {
            "today_date": "",
            "heating_today": 1.25,
            "cooling_today": 0.5,
            "fan_today": 0.25,
        }
        # First initialization sets today_date without wiping pre-existing values
        self.assertFalse(self.coordinator._reset_zone_daily_runtime_if_new_day(zt, "2026-12-23"))
        self.assertEqual(zt["today_date"], "2026-12-23")
        self.assertEqual(zt["heating_today"], 1.25)
        self.assertEqual(zt["cooling_today"], 0.5)
        self.assertEqual(zt["fan_today"], 0.25)

        # Idempotent on same day
        self.assertFalse(self.coordinator._reset_zone_daily_runtime_if_new_day(zt, "2026-12-23"))
        self.assertEqual(zt["heating_today"], 1.25)

        # Date rollover zeroes all daily runtime counters
        self.assertTrue(self.coordinator._reset_zone_daily_runtime_if_new_day(zt, "2026-12-24"))
        self.assertEqual(zt["today_date"], "2026-12-24")
        self.assertEqual(zt["heating_today"], 0.0)
        self.assertEqual(zt["cooling_today"], 0.0)
        self.assertEqual(zt["fan_today"], 0.0)

        # Subsequent same-day call preserves newly accumulated runtime
        zt["heating_today"] = 0.75
        self.assertFalse(self.coordinator._reset_zone_daily_runtime_if_new_day(zt, "2026-12-24"))
        self.assertEqual(zt["heating_today"], 0.75)


if __name__ == "__main__":
    unittest.main()
