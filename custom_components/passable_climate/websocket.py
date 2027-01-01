"""WebSocket API handlers for Passable Smart Climate Engine."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import (
    CONF_OUTAGE_BATTERY_SOC_ENTITY,
    CONF_OUTAGE_CRITICAL_DISABLE_COOL,
    CONF_OUTAGE_CRITICAL_ENABLED,
    CONF_OUTAGE_CRITICAL_HEAT_TEMP,
    CONF_OUTAGE_CRITICAL_SOC_PCT,
    CONF_OUTAGE_DOWNSTAIRS_CONDENSER_BREAKER,
    CONF_OUTAGE_DOWNSTAIRS_ECO_BOOLEAN,
    CONF_OUTAGE_ECO_COOL_TEMP,
    CONF_OUTAGE_ECO_HEAT_TEMP,
    CONF_OUTAGE_ENABLED,
    CONF_OUTAGE_SOC_HYSTERESIS_PCT,
    CONF_OUTAGE_SOLAR_BOOST_ENABLED,
    CONF_OUTAGE_SOLAR_BOOST_HEAT_TEMP,
    CONF_OUTAGE_SOLAR_BOOST_MIN_KW,
    CONF_OUTAGE_SOLAR_BOOST_MIN_SOC_PCT,
    CONF_OUTAGE_SUPPRESS_OVERSHOOT,
    CONF_OUTAGE_UPSTAIRS_CONDENSER_BREAKER,
    CONF_OUTAGE_UPSTAIRS_ECO_BOOLEAN,
    CONF_PAUSE_CIRCULATION_ON_OUTAGE,
    CONF_POWER_GRID_ENTITY,
    DOMAIN,
)
from .coordinator import SmartClimateCoordinator

_LOGGER = logging.getLogger(__name__)


def _get_coordinator(hass: HomeAssistant) -> SmartClimateCoordinator | None:
    for val in hass.data.get(DOMAIN, {}).values():
        if isinstance(val, SmartClimateCoordinator):
            return val
    return None


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register WebSocket API commands for the bundled passable-hvac-card."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("websocket_registered"):
        return
    domain_data["websocket_registered"] = True

    websocket_api.async_register_command(hass, ws_get_outage_settings)
    websocket_api.async_register_command(hass, ws_update_outage_settings)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_outage_settings",
    }
)
@websocket_api.async_response
async def ws_get_outage_settings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return current Grid Outage Saver settings and live tier snapshot."""
    coord = _get_coordinator(hass)
    if not coord:
        connection.send_error(
            msg["id"], "not_found", "Passable Smart Climate Engine is not loaded."
        )
        return
    connection.send_result(msg["id"], {"grid_outage": coord.get_outage_snapshot()})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_outage_settings",
        vol.Required("options"): dict,
    }
)
@websocket_api.async_response
async def ws_update_outage_settings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Validate, persist, and apply Grid Outage Saver settings without reloading."""
    coord = _get_coordinator(hass)
    if not coord:
        connection.send_error(
            msg["id"], "not_found", "Passable Smart Climate Engine is not loaded."
        )
        return

    raw = msg.get("options") or {}
    updates: dict[str, Any] = {}

    for b_key in (
        CONF_OUTAGE_ENABLED,
        CONF_PAUSE_CIRCULATION_ON_OUTAGE,
        CONF_OUTAGE_SUPPRESS_OVERSHOOT,
        CONF_OUTAGE_CRITICAL_ENABLED,
        CONF_OUTAGE_CRITICAL_DISABLE_COOL,
        CONF_OUTAGE_SOLAR_BOOST_ENABLED,
    ):
        if b_key in raw:
            updates[b_key] = bool(raw[b_key])

    for s_key in (
        CONF_POWER_GRID_ENTITY,
        CONF_OUTAGE_BATTERY_SOC_ENTITY,
        CONF_OUTAGE_UPSTAIRS_ECO_BOOLEAN,
        CONF_OUTAGE_DOWNSTAIRS_ECO_BOOLEAN,
        CONF_OUTAGE_UPSTAIRS_CONDENSER_BREAKER,
        CONF_OUTAGE_DOWNSTAIRS_CONDENSER_BREAKER,
    ):
        if s_key in raw:
            updates[s_key] = str(raw[s_key] or "").strip()

    float_bounds = {
        CONF_OUTAGE_ECO_HEAT_TEMP: (45.0, 72.0),
        CONF_OUTAGE_ECO_COOL_TEMP: (72.0, 92.0),
        CONF_OUTAGE_CRITICAL_HEAT_TEMP: (45.0, 68.0),
        CONF_OUTAGE_SOLAR_BOOST_HEAT_TEMP: (55.0, 75.0),
        CONF_OUTAGE_SOLAR_BOOST_MIN_KW: (0.3, 10.0),
    }
    for f_key, (lo, hi) in float_bounds.items():
        if f_key in raw:
            try:
                updates[f_key] = round(max(lo, min(hi, float(raw[f_key]))), 1)
            except (TypeError, ValueError):
                connection.send_error(
                    msg["id"],
                    "invalid_format",
                    f"{f_key} must be a number between {lo} and {hi}.",
                )
                return

    int_bounds = {
        CONF_OUTAGE_CRITICAL_SOC_PCT: (5, 45),
        CONF_OUTAGE_SOC_HYSTERESIS_PCT: (2, 15),
        CONF_OUTAGE_SOLAR_BOOST_MIN_SOC_PCT: (35, 95),
    }
    for i_key, (lo, hi) in int_bounds.items():
        if i_key in raw:
            try:
                updates[i_key] = max(lo, min(hi, int(round(float(raw[i_key])))))
            except (TypeError, ValueError):
                connection.send_error(
                    msg["id"],
                    "invalid_format",
                    f"{i_key} must be a number between {lo} and {hi}.",
                )
                return

    snapshot = await coord.async_update_outage_options(updates)
    connection.send_result(msg["id"], {"success": True, "grid_outage": snapshot})
