"""Config flow for AirTouch Home (cloud)."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD

from .api import AirTouchAuthError, AirTouchCloud, AirTouchError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CONF_DEVICE_ID = "device_id"

STEP_USER = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_DEVICE_ID): str,
    }
)


class AirTouchHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the AirTouch Home config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = AirTouchCloud(
                user_input[CONF_EMAIL],
                user_input[CONF_PASSWORD],
                user_input.get(CONF_DEVICE_ID),
            )

            def _validate() -> str:
                client.login()
                device_id = client.device_id or client.discover_device_id()
                client.connect()
                client.fetch_devices()
                client.disconnect()
                return device_id

            try:
                device_id = await self.hass.async_add_executor_job(_validate)
            except AirTouchAuthError:
                errors["base"] = "invalid_auth"
            except AirTouchError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error validating AirTouch Home")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(str(device_id))
                self._abort_if_unique_id_configured()
                data = {
                    CONF_EMAIL: user_input[CONF_EMAIL],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_DEVICE_ID: device_id,
                }
                return self.async_create_entry(
                    title=f"AirTouch Home ({device_id})", data=data
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER, errors=errors
        )
