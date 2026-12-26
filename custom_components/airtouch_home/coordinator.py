"""Data coordinator for AirTouch Home."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AirTouchCloud, AirTouchError
from .const import SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class AirTouchCoordinator(DataUpdateCoordinator[dict]):
    """Keeps a persistent cloud connection and exposes {DID: device}."""

    def __init__(self, hass: HomeAssistant, client: AirTouchCloud) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="airtouch_home",
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.client = client
        # Live pushes from the hub -> refresh entities immediately.
        client.on_push = self._handle_push

    def _handle_push(self) -> None:
        _LOGGER.debug("coordinator applying pushed update (%d devices)", len(self.client.devices))
        self.hass.loop.call_soon_threadsafe(
            self.async_set_updated_data, dict(self.client.devices)
        )

    async def _async_update_data(self) -> dict:
        # Watchdog: if the push channel dropped, re-establish it so live
        # updates resume (don't wait for a fetch to fail first).
        if not await self.hass.async_add_executor_job(self.client.is_connected):
            _LOGGER.debug("MQTT not connected at poll; reconnecting")
            try:
                await self.hass.async_add_executor_job(self.client.reconnect)
            except AirTouchError as err:
                raise UpdateFailed(f"reconnect failed: {err}") from err
        try:
            devices = await self.hass.async_add_executor_job(self.client.fetch_devices)
        except AirTouchError as err:
            # Token likely expired or connection dropped; try a full reconnect once.
            _LOGGER.debug("refresh failed (%s); reconnecting", err)
            try:
                await self.hass.async_add_executor_job(self.client.reconnect)
                devices = await self.hass.async_add_executor_job(self.client.fetch_devices)
            except AirTouchError as err2:
                raise UpdateFailed(str(err2)) from err2
        return dict(devices)

    async def async_set_device_state(self, did: str, changes: dict) -> None:
        await self.hass.async_add_executor_job(self.client.set_state, did, changes)
        # Reflect immediately; a push will follow.
        self.async_set_updated_data(dict(self.client.devices))
