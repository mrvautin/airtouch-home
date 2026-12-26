"""Climate entities for AirTouch Home: the AC unit and each zone."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, TYPE_AC, TYPE_ZONE
from .coordinator import AirTouchCoordinator

AC_MODE_TO_HVAC = {
    "cool": HVACMode.COOL,
    "heat": HVACMode.HEAT,
    "fan": HVACMode.FAN_ONLY,
    "dry": HVACMode.DRY,
    "auto": HVACMode.AUTO,
}
HVAC_TO_AC_MODE = {v: k for k, v in AC_MODE_TO_HVAC.items()}


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AirTouchCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[ClimateEntity] = []
    for did, dev in (coordinator.data or {}).items():
        if dev.get("type") == TYPE_AC:
            entities.append(AirTouchACClimate(coordinator, entry, did))
        elif dev.get("type") == TYPE_ZONE:
            entities.append(AirTouchZoneClimate(coordinator, entry, did))
    async_add_entities(entities)


class _Base(CoordinatorEntity[AirTouchCoordinator], ClimateEntity):
    _attr_has_entity_name = False
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self, coordinator: AirTouchCoordinator, entry: ConfigEntry, did: str
    ) -> None:
        super().__init__(coordinator)
        self._did = did
        self._entry = entry
        self._attr_unique_id = did

    @property
    def _dev(self) -> dict:
        return self.coordinator.data.get(self._did, {})

    @property
    def _state(self) -> dict:
        return self._dev.get("state", {}) or {}

    @property
    def _info(self) -> dict:
        return self._dev.get("info", {}) or {}

    @property
    def _data(self) -> dict:
        return self._dev.get("data", {}) or {}

    @property
    def name(self) -> str | None:
        return self._info.get("name") or self._did

    @property
    def available(self) -> bool:
        return super().available and self._data.get("online", "yes") != "no"

    @property
    def native_current_temperature(self) -> float | None:
        return _to_float(self._data.get("temperature"))

    @property
    def native_target_temperature(self) -> float | None:
        return _to_float(self._state.get("setpoint"))

    @property
    def device_info(self) -> DeviceInfo:
        console = str(self._entry.data.get("device_id"))
        return DeviceInfo(
            identifiers={(DOMAIN, console)},
            manufacturer="Polyaire",
            name=f"AirTouch Home {console}",
            model="AirTouch 5",
        )


class AirTouchACClimate(_Base):
    """The ducted AC unit."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    @property
    def _capability(self) -> dict:
        return self._info.get("capability", {}) or {}

    @property
    def hvac_modes(self) -> list[HVACMode]:
        modes = [HVACMode.OFF]
        for key in self._capability:
            if key in AC_MODE_TO_HVAC:
                modes.append(AC_MODE_TO_HVAC[key])
        return modes or [HVACMode.OFF, HVACMode.COOL]

    @property
    def hvac_mode(self) -> HVACMode:
        if self._state.get("power") == "off":
            return HVACMode.OFF
        return AC_MODE_TO_HVAC.get(self._state.get("mode"), HVACMode.COOL)

    @property
    def fan_modes(self) -> list[str]:
        mode = self._state.get("mode", "cool")
        fans = (self._capability.get(mode) or {}).get("fanspeed")
        if fans:
            return list(fans)
        # union across modes as a fallback
        seen: list[str] = []
        for cap in self._capability.values():
            for f in cap.get("fanspeed", []):
                if f not in seen:
                    seen.append(f)
        return seen or ["auto", "low", "med", "high", "intel"]

    @property
    def fan_mode(self) -> str | None:
        return self._state.get("fanspeed")

    def _setpoint_range(self) -> tuple[float, float]:
        mode = self._state.get("mode", "cool")
        rng = (self._capability.get(mode) or {}).get("setpoint") or {}
        return float(rng.get("min", 16)), float(rng.get("max", 30))

    @property
    def min_temp(self) -> float:
        return self._setpoint_range()[0]

    @property
    def max_temp(self) -> float:
        return self._setpoint_range()[1]

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_set_device_state(self._did, {"power": "off"})
            return
        changes = {"power": "on"}
        ac_mode = HVAC_TO_AC_MODE.get(hvac_mode)
        if ac_mode:
            changes["mode"] = ac_mode
        await self.coordinator.async_set_device_state(self._did, changes)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self.coordinator.async_set_device_state(self._did, {"fanspeed": fan_mode})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is not None:
            await self.coordinator.async_set_device_state(
                self._did, {"setpoint": f"{float(temp):.1f}"}
            )

    async def async_turn_on(self) -> None:
        await self.coordinator.async_set_device_state(self._did, {"power": "on"})

    async def async_turn_off(self) -> None:
        await self.coordinator.async_set_device_state(self._did, {"power": "off"})


class AirTouchZoneClimate(_Base):
    """An individual zone (damper + optional temperature sensor)."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_min_temp = 16
    _attr_max_temp = 30

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.OFF if self._state.get("power") == "off" else HVACMode.HEAT_COOL

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "damper_percent": _to_float(self._data.get("damper")),
            "auto": self._state.get("auto"),
            "spill": self._data.get("spill"),
            "battery_low": self._data.get("battery_low"),
            "temperature_control_locked": self._data.get("lock_temp_ctrl"),
        }

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        power = "off" if hvac_mode == HVACMode.OFF else "on"
        await self.coordinator.async_set_device_state(self._did, {"power": power})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is not None:
            await self.coordinator.async_set_device_state(
                self._did, {"setpoint": f"{float(temp):.1f}", "auto": True}
            )

    async def async_turn_on(self) -> None:
        await self.coordinator.async_set_device_state(self._did, {"power": "on"})

    async def async_turn_off(self) -> None:
        await self.coordinator.async_set_device_state(self._did, {"power": "off"})
