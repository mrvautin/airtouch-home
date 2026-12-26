"""The AirTouch Home (cloud) integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import AirTouchAuthError, AirTouchCloud, AirTouchError
from .const import DOMAIN
from .coordinator import AirTouchCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CLIMATE]

CONF_DEVICE_ID = "device_id"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up AirTouch Home from a config entry."""
    client = AirTouchCloud(
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_DEVICE_ID),
    )

    def _bootstrap() -> None:
        client.login()
        client.connect()
        client.fetch_devices()

    try:
        await hass.async_add_executor_job(_bootstrap)
    except AirTouchAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except AirTouchError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = AirTouchCoordinator(hass, client)
    coordinator.async_set_updated_data(dict(client.devices))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(
        lambda: hass.async_add_executor_job(client.disconnect)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
