"""Passable Smart Climate Engine Integration.

Intelligent psychrometric window advisor, convective circulation engine,
and dual-zone thermal model trainer for Home Assistant.
"""

from __future__ import annotations

import datetime
import json
import logging
import pathlib
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started

from .const import (
    CONF_INFLUX_RETRAIN_HOURS,
    DEFAULT_INFLUX_RETRAIN_HOURS,
    DOMAIN,
    FRONTEND_URL_PATH,
    PLATFORMS,
)
from .coordinator import SmartClimateCoordinator
from .websocket import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

SERVICE_RETRAIN_MODELS = "retrain_models"
SERVICE_REFRESH_PLAN = "refresh_plan"
SERVICE_RESET_FILTER = "reset_filter"


def _get_integration_version() -> str:
    """Read integration version from manifest.json."""
    try:
        manifest_path = pathlib.Path(__file__).parent / "manifest.json"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return str(data.get("version", "1.3.0"))
    except Exception:
        return "1.3.0"


async def _async_register_lovelace_resource(hass: HomeAssistant, version: str) -> None:
    """Register/version-bump bundled passable-hvac-card and remove legacy standalone duplicates."""
    try:
        lovelace = hass.data.get("lovelace")
        if not lovelace:
            domain_data = hass.data.setdefault(DOMAIN, {})
            if not domain_data.get("lovelace_listener_scheduled"):
                domain_data["lovelace_listener_scheduled"] = True

                @callback
                def _on_started(_event: Event) -> None:
                    hass.async_create_task(_async_register_lovelace_resource(hass, version))

                hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)
            return

        resources = getattr(lovelace, "resources", None)
        if not resources or not hasattr(resources, "async_create_item"):
            return

        if not resources.loaded:
            await resources.async_load()

        url_path = f"{FRONTEND_URL_PATH}?v={version}"
        found_bundled = False
        for resource in list(resources.async_items()):
            existing_url = str(resource.get("url", ""))
            res_id = resource.get("id")
            if existing_url.startswith(FRONTEND_URL_PATH):
                found_bundled = True
                if (
                    existing_url != url_path
                    and res_id is not None
                    and hasattr(resources, "async_update_item")
                ):
                    await resources.async_update_item(
                        res_id, {"res_type": "module", "url": url_path}
                    )
                    _LOGGER.info("Updated Passable HVAC Card resource: %s", url_path)
            elif (
                ("passable-hvac-card/passable-hvac-card.js" in existing_url)
                and res_id is not None
                and hasattr(resources, "async_delete_item")
            ):
                try:
                    await resources.async_delete_item(res_id)
                    _LOGGER.info("Removed legacy standalone HVAC card resource: %s", existing_url)
                except Exception as del_err:
                    _LOGGER.debug("Could not remove legacy resource %s: %s", existing_url, del_err)

        if not found_bundled:
            await resources.async_create_item({"res_type": "module", "url": url_path})
            _LOGGER.info("Registered bundled Passable HVAC Card resource: %s", url_path)
    except Exception as err:
        _LOGGER.debug("Could not automatically register Passable HVAC Card resource: %s", err)


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Register static frontend path for the bundled passable-hvac-card."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("frontend_registered"):
        return

    card_path = pathlib.Path(__file__).parent / "frontend" / "passable-hvac-card.js"
    if not await hass.async_add_executor_job(card_path.is_file):
        _LOGGER.warning("Bundled Passable HVAC Card not found at %s", card_path)
        return

    try:
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [StaticPathConfig(FRONTEND_URL_PATH, str(card_path), cache_headers=False)]
        )
        domain_data["frontend_registered"] = True
        _LOGGER.info("Passable HVAC Card registered at %s", FRONTEND_URL_PATH)
    except Exception:
        try:
            hass.http.register_static_path(FRONTEND_URL_PATH, str(card_path), cache_headers=False)
            domain_data["frontend_registered"] = True
            _LOGGER.info("Passable HVAC Card registered at %s (legacy)", FRONTEND_URL_PATH)
        except Exception as legacy_err:
            _LOGGER.error("Failed to register HVAC card static path: %s", legacy_err)
            return

    version = await hass.async_add_executor_job(_get_integration_version)
    hass.async_create_task(_async_register_lovelace_resource(hass, version))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Passable Smart Climate Engine from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    coordinator = SmartClimateCoordinator(hass=hass, entry=entry)

    # Initialize coordinator: load cached models, circulation memory, and latch
    await coordinator.async_initialize()

    # Setup reactive listeners for window contacts, grid outage, and profile updates
    coordinator.async_setup_listeners()

    # Register bundled frontend card & WebSocket API commands
    await _async_register_frontend(hass)
    async_register_websocket_commands(hass)

    # Store coordinator instance in runtime_data and domain registry
    entry.runtime_data = coordinator
    hass.data[DOMAIN][entry.entry_id] = coordinator

    entry.async_on_unload(coordinator.async_unload)

    # Perform an initial telemetry pass before platform registration so initial values are ready
    await coordinator._async_update_telemetry()

    # Register platforms (sensor, binary_sensor, button, number) before first refresh
    # so RestoreNumber entities populate comfort_settings prior to initial evaluation
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Perform first refresh
    await coordinator.async_config_entry_first_refresh()

    # If no models are cached yet, trigger background retraining
    if not coordinator.models:
        _LOGGER.info("Passable Smart Climate: No cached models found; triggering initial background regression training.")
        entry.async_create_background_task(
            hass, coordinator.async_retrain_models(), "passable_climate_initial_train"
        )

    # Scheduled retraining interval
    retrain_h = float(
        entry.options.get(
            CONF_INFLUX_RETRAIN_HOURS,
            entry.data.get(CONF_INFLUX_RETRAIN_HOURS, DEFAULT_INFLUX_RETRAIN_HOURS),
        )
    )
    if retrain_h > 0:
        async def _scheduled_retrain(_now: Any) -> None:
            await coordinator.async_retrain_models()

        entry.async_on_unload(
            async_track_time_interval(
                hass, _scheduled_retrain, datetime.timedelta(hours=retrain_h)
            )
        )

    # Enable actuation only once Home Assistant has fully started and restored all entities
    async def _enable_actuation(_hass: HomeAssistant) -> None:
        coordinator.actuation_enabled = True
        await coordinator.async_request_refresh()

    if unsub_started := async_at_started(hass, _enable_actuation):
        entry.async_on_unload(unsub_started)

    # Register update listener for options flow changes
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    # Register integration domain services if not already registered
    async def handle_retrain_models(call: ServiceCall) -> None:
        """Service call handler to retrain all models."""
        _LOGGER.info("Passable Smart Climate: Retrain models service invoked.")
        for coord in hass.data.get(DOMAIN, {}).values():
            if isinstance(coord, SmartClimateCoordinator):
                coord.entry.async_create_background_task(
                    hass, coord.async_retrain_models(), "passable_climate_service_retrain"
                )

    async def handle_refresh_plan(call: ServiceCall) -> None:
        """Service call handler to force immediate re-evaluation."""
        _LOGGER.info("Passable Smart Climate: Refresh plan service invoked.")
        for coord in hass.data.get(DOMAIN, {}).values():
            if isinstance(coord, SmartClimateCoordinator):
                await coord.async_request_refresh()

    async def handle_reset_filter(call: ServiceCall) -> None:
        """Service call handler to reset HVAC filter runtime for a zone."""
        zone = str(call.data.get("zone", "downstairs")).lower().strip()
        _LOGGER.info("Passable Smart Climate: Reset filter service invoked for zone=%s.", zone)
        for coord in hass.data.get(DOMAIN, {}).values():
            if isinstance(coord, SmartClimateCoordinator):
                await coord.async_reset_filter(zone)

    if not hass.services.has_service(DOMAIN, SERVICE_RETRAIN_MODELS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_RETRAIN_MODELS,
            handle_retrain_models,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH_PLAN):
        hass.services.async_register(
            DOMAIN,
            SERVICE_REFRESH_PLAN,
            handle_refresh_plan,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_RESET_FILTER):
        hass.services.async_register(
            DOMAIN,
            SERVICE_RESET_FILTER,
            handle_reset_filter,
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    coordinator: SmartClimateCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator:
        coordinator.async_unload()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)

    # If no entries remain, clean up services
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_RETRAIN_MODELS)
        hass.services.async_remove(DOMAIN, SERVICE_REFRESH_PLAN)
        hass.services.async_remove(DOMAIN, SERVICE_RESET_FILTER)

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options are updated (skipping in-place card/switch writes)."""
    coordinator: SmartClimateCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator and getattr(coordinator, "_skip_next_reload", False):
        coordinator._skip_next_reload = False
        return
    await hass.config_entries.async_reload(entry.entry_id)
