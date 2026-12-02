"""Platform for Control4 Climate."""

from __future__ import annotations

import logging
from typing import Any

from pyControl4.climate import C4Climate

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    FAN_AUTO,
    FAN_DIFFUSE,
    FAN_ON,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity, get_items_of_category
from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONF_THERMOSTAT_ROOM_MAP,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "comfort"
CONTROL4_PROXY = {"control4_thermostat_proxy", "thermostatV2"}

CONTROL4_HVAC_MODE_OFF = "Off"
CONTROL4_HVAC_MODE_HEAT = "Heat"
CONTROL4_HVAC_MODE_COOL = "Cool"
CONTROL4_HVAC_MODE_HEAT_COOL = "Auto"
CONTROL4_HVAC_MODE_AUX_HEAT = "Emergency Heat"

CONTROL4_FAN_MODE_ON = "On"
CONTROL4_FAN_MODE_AUTO = "Auto"
CONTROL4_FAN_MODE_DIFFUSE = "Circulate"
MIN_TEMP_RANGE = 2

CONTROL4_HVAC_MODES = {
    HVACMode.OFF: CONTROL4_HVAC_MODE_OFF,
    HVACMode.HEAT: CONTROL4_HVAC_MODE_HEAT,
    HVACMode.COOL: CONTROL4_HVAC_MODE_COOL,
    HVACMode.HEAT_COOL: CONTROL4_HVAC_MODE_HEAT_COOL,
}

HVAC_MODES = {
    CONTROL4_HVAC_MODE_OFF: HVACMode.OFF,
    CONTROL4_HVAC_MODE_HEAT: HVACMode.HEAT,
    CONTROL4_HVAC_MODE_AUX_HEAT: HVACMode.HEAT,
    CONTROL4_HVAC_MODE_COOL: HVACMode.COOL,
    CONTROL4_HVAC_MODE_HEAT_COOL: HVACMode.HEAT_COOL,
}

CONTROL4_FAN_MODES = {
    FAN_ON: CONTROL4_FAN_MODE_ON,
    FAN_AUTO: CONTROL4_FAN_MODE_AUTO,
    FAN_DIFFUSE: CONTROL4_FAN_MODE_DIFFUSE,
}

FAN_MODES = {
    CONTROL4_FAN_MODE_ON: FAN_ON,
    CONTROL4_FAN_MODE_AUTO: FAN_AUTO,
    CONTROL4_FAN_MODE_DIFFUSE: FAN_DIFFUSE,
}

ATTR_HUMIDITY = "HUMIDITY"
ATTR_TEMPERATURE_F = "TEMPERATURE_F"
ATTR_TEMPERATURE_C = "TEMPERATURE_C"
ATTR_FAN_MODE = "FAN_MODE"
ATTR_FAN_STATE = "FAN_STATE"
ATTR_FAN_MODES_LIST = "FAN_MODES_LIST"
ATTR_HVAC_STATE = "HVAC_STATE"
ATTR_HVAC_MODE = "HVAC_MODE"
ATTR_HVAC_MODES_LIST = "HVAC_MODES_LIST"
ATTR_HOLD_MODE = "HOLD_MODE"
ATTR_HOLD_MODES_LIST = "HOLD_MODES_LIST"
ATTR_SETPOINT_HEAT_F = "SETPOINT_HEAT_F"
ATTR_HEAT_SETPOINT_F = "HEAT_SETPOINT_F"
ATTR_SETPOINT_HEAT_C = "SETPOINT_HEAT_C"
ATTR_HEAT_SETPOINT_C = "HEAT_SETPOINT_C"
ATTR_SETPOINT_COOL_F = "SETPOINT_COOL_F"
ATTR_COOL_SETPOINT_F = "COOL_SETPOINT_F"
ATTR_SETPOINT_COOL_C = "SETPOINT_COOL_C"
ATTR_COOL_SETPOINT_C = "COOL_SETPOINT_C"
ATTR_SCALE = "SCALE"

SETUP_HAS_HUMIDITY = "has_humidity"
SETUP_CURRENT_TEMP_RES_F = "current_temperature_resolution_f"
SETUP_CURRENT_TEMP_RES_C = "current_temperature_resolution_c"
SETUP_SETPOINT_HEAT_RES_F = "setpoint_heat_resolution_f"
SETUP_SETPOINT_COOL_RES_F = "setpoint_cool_resolution_f"
SETUP_SETPOINT_HEAT_RES_C = "setpoint_heat_resolution_c"
SETUP_SETPOINT_COOL_RES_C = "setpoint_cool_resolution_c"
SETUP_SETPOINT_DEADBAND_F = "setpoint_heatcool_deadband_f"
SETUP_SETPOINT_DEADBAND_C = "setpoint_heatcool_deadband_c"
SETUP_HEAT_MIN_C = "setpoint_heat_min_c"
SETUP_HEAT_MAX_C = "setpoint_heat_max_c"
SETUP_COOL_MIN_C = "setpoint_cool_min_c"
SETUP_COOL_MAX_C = "setpoint_cool_max_c"
SETUP_HEAT_MIN_F = "setpoint_heat_min_f"
SETUP_HEAT_MAX_F = "setpoint_heat_max_f"
SETUP_COOL_MIN_F = "setpoint_cool_min_f"
SETUP_COOL_MAX_F = "setpoint_cool_max_f"


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 climate thermostats from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director = entry_data[CONF_DIRECTOR]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID, {})
    thermostat_room_map = entry_data.get(CONF_THERMOSTAT_ROOM_MAP, {})

    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)
    entity_list: list[Control4Climate] = []

    for item in items_of_category:
        try:
            if (
                item["type"] != CONTROL4_ENTITY_TYPE
                or item.get("proxy") not in CONTROL4_PROXY
            ):
                continue
            item_name = str(item["name"])
            item_id = item["id"]
            item_area = thermostat_room_map.get(item_id) or item.get("roomName")
            item_parent_id = item["parentId"]

            parent_item = items_by_id.get(item_parent_id)
            if parent_item is None:
                parent_item = next(
                    (p for p in items_of_category if p.get("id") == item_parent_id),
                    None,
                )
            item_manufacturer = (
                parent_item.get("manufacturer") if parent_item else None
            )
            item_device_name = parent_item.get("name") if parent_item else None
            item_model = parent_item.get("model") if parent_item else None

            try:
                item_setup_info = await director.get_item_setup(item_id)
            except Exception:  # noqa: BLE001
                item_setup_info = {}
            _LOGGER.debug("Climate Setup (%s): %s", item_name, item_setup_info)
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)

        entity_list.append(
            Control4Climate(
                entry_data,
                entry,
                item_name,
                item_id,
                item_device_name,
                item_manufacturer,
                item_model,
                item_parent_id,
                item_area,
                item_attributes,
                item_setup_info.get("thermostat_setup")
                if isinstance(item_setup_info, dict)
                else None,
            )
        )

    if entity_list:
        async_add_entities(entity_list)


class Control4Climate(Control4Entity, ClimateEntity):  # type: ignore[misc]
    """Control4 climate entity."""

    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self,
        entry_data: dict,
        entry: ConfigEntry,
        name: str,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_id: int,
        device_area: str | None,
        device_attributes: dict,
        thermostat_setup: dict | None,
    ) -> None:
        """Initialize Control4 climate entity."""
        super().__init__(
            entry_data,
            entry,
            name,
            idx,
            device_name,
            device_manufacturer,
            device_model,
            device_id,
            device_area,
            device_attributes,
        )
        self._thermostat_setup: dict[str, Any] = (
            thermostat_setup if isinstance(thermostat_setup, dict) else {}
        )
        self._aux_heat_active = False

    def create_api_object(self) -> C4Climate:
        """Create a pyControl4 C4Climate using the latest refreshed director."""
        return C4Climate(self.entry_data[CONF_DIRECTOR], self._idx)

    @property
    def native_temperature_unit(self) -> str:
        """Return the native temperature unit of this thermostat."""
        scale = str(self._extra_state_attributes.get(ATTR_SCALE, ""))
        if "f" in scale.lower():
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    def current_humidity(self) -> float | None:  # type: ignore[override]
        """Return the current humidity if supported."""
        if not self._thermostat_setup.get(SETUP_HAS_HUMIDITY, False):
            return None
        return _to_float(self._extra_state_attributes.get(ATTR_HUMIDITY))

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current ambient temperature."""
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            return _to_float(self._extra_state_attributes.get(ATTR_TEMPERATURE_F))
        return _to_float(self._extra_state_attributes.get(ATTR_TEMPERATURE_C))

    @property
    def fan_mode(self) -> str | None:  # type: ignore[override]
        """Return the current fan mode, or None when fan modes are unsupported."""
        if not self.fan_modes:
            return None
        fan_mode = self._extra_state_attributes.get(ATTR_FAN_MODE)
        return FAN_MODES.get(fan_mode)

    @property
    def fan_modes(self) -> list[str] | None:  # type: ignore[override]
        """Return supported fan modes, or None if the thermostat has no fan modes."""
        raw = self._extra_state_attributes.get(ATTR_FAN_MODES_LIST)
        if not raw or not isinstance(raw, str):
            return None
        modes = [
            FAN_MODES[m.strip()]
            for m in raw.split(",")
            if m.strip() in FAN_MODES
        ]
        return modes or None

    @property
    def preset_modes(self) -> list[str] | None:  # type: ignore[override]
        """Return available hold/preset modes."""
        raw = self._extra_state_attributes.get(ATTR_HOLD_MODES_LIST)
        if not raw or not isinstance(raw, str):
            return None
        modes = [m.strip() for m in raw.split(",") if m.strip()]
        return modes or None

    @property
    def preset_mode(self) -> str | None:  # type: ignore[override]
        """Return the current hold/preset mode."""
        if not self.preset_modes:
            return None
        return self._extra_state_attributes.get(ATTR_HOLD_MODE)

    @property
    def hvac_action(self) -> HVACAction | None:  # type: ignore[override]
        """Return current HVAC action (IDLE when active mode is not calling for heat/cool)."""
        hvac_state = str(self._extra_state_attributes.get(ATTR_HVAC_STATE, ""))
        if "cool" in hvac_state.lower():
            return HVACAction.COOLING
        if "heat" in hvac_state.lower():
            return HVACAction.HEATING
        fan_state = str(self._extra_state_attributes.get(ATTR_FAN_STATE, ""))
        if "on" in fan_state.lower():
            return HVACAction.FAN
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        return HVACAction.IDLE

    @property
    def hvac_mode(self) -> HVACMode:  # type: ignore[override]
        """Return current HVAC Mode."""
        hvac_mode = self._extra_state_attributes.get(ATTR_HVAC_MODE, "")
        return HVAC_MODES.get(hvac_mode, HVACMode.OFF)

    @property
    def hvac_modes(self) -> list[HVACMode]:  # type: ignore[override]
        """Return supported HVAC modes."""
        active_modes: list[HVACMode] = []
        c4modes_str = str(self._extra_state_attributes.get(ATTR_HVAC_MODES_LIST, ""))
        for mode in (m.strip() for m in c4modes_str.split(",") if m.strip()):
            if mode in HVAC_MODES and HVAC_MODES[mode] not in active_modes:
                active_modes.append(HVAC_MODES[mode])
        if not active_modes:
            active_modes.append(HVACMode.OFF)
        return active_modes

    def _get_heat_setpoint(self) -> float | None:
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            for key in (ATTR_SETPOINT_HEAT_F, ATTR_HEAT_SETPOINT_F):
                if key in self._extra_state_attributes:
                    return _to_float(self._extra_state_attributes.get(key))
        else:
            for key in (ATTR_SETPOINT_HEAT_C, ATTR_HEAT_SETPOINT_C):
                if key in self._extra_state_attributes:
                    return _to_float(self._extra_state_attributes.get(key))
        return None

    def _get_cool_setpoint(self) -> float | None:
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            for key in (ATTR_SETPOINT_COOL_F, ATTR_COOL_SETPOINT_F):
                if key in self._extra_state_attributes:
                    return _to_float(self._extra_state_attributes.get(key))
        else:
            for key in (ATTR_SETPOINT_COOL_C, ATTR_COOL_SETPOINT_C):
                if key in self._extra_state_attributes:
                    return _to_float(self._extra_state_attributes.get(key))
        return None

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature for single-setpoint modes."""
        if self.hvac_mode == HVACMode.HEAT:
            return self._get_heat_setpoint()
        if self.hvac_mode == HVACMode.COOL:
            return self._get_cool_setpoint()
        return None

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return upper target temperature in HEAT_COOL mode."""
        if self.hvac_mode != HVACMode.HEAT_COOL:
            return None
        return self._get_cool_setpoint()

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return lower target temperature in HEAT_COOL mode."""
        if self.hvac_mode != HVACMode.HEAT_COOL:
            return None
        return self._get_heat_setpoint()

    @property
    def native_min_temp(self) -> float:
        """Return minimum setpoint temperature from thermostat setup when available."""
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            candidates = [
                _to_float(self._thermostat_setup.get(k))
                for k in (SETUP_HEAT_MIN_F, SETUP_COOL_MIN_F)
            ]
        else:
            candidates = [
                _to_float(self._thermostat_setup.get(k))
                for k in (SETUP_HEAT_MIN_C, SETUP_COOL_MIN_C)
            ]
        valid = [c for c in candidates if c is not None]
        if valid:
            return min(valid)
        return super().native_min_temp

    @property
    def native_max_temp(self) -> float:
        """Return maximum setpoint temperature from thermostat setup when available."""
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            candidates = [
                _to_float(self._thermostat_setup.get(k))
                for k in (SETUP_HEAT_MAX_F, SETUP_COOL_MAX_F)
            ]
        else:
            candidates = [
                _to_float(self._thermostat_setup.get(k))
                for k in (SETUP_HEAT_MAX_C, SETUP_COOL_MAX_C)
            ]
        valid = [c for c in candidates if c is not None]
        if valid:
            return max(valid)
        return super().native_max_temp

    @property
    def precision(self) -> float:
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            res = _to_float(self._thermostat_setup.get(SETUP_CURRENT_TEMP_RES_F))
        else:
            res = _to_float(self._thermostat_setup.get(SETUP_CURRENT_TEMP_RES_C))
        return res if res is not None else PRECISION_WHOLE

    @property
    def target_temperature_step(self) -> float:  # type: ignore[override]
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            res = _to_float(
                self._thermostat_setup.get(SETUP_SETPOINT_HEAT_RES_F)
                or self._thermostat_setup.get(SETUP_SETPOINT_COOL_RES_F)
            )
        else:
            res = _to_float(
                self._thermostat_setup.get(SETUP_SETPOINT_HEAT_RES_C)
                or self._thermostat_setup.get(SETUP_SETPOINT_COOL_RES_C)
            )
        return res if res is not None else PRECISION_WHOLE

    @property
    def supported_features(self) -> ClimateEntityFeature:  # type: ignore[override]
        """Dynamically advertise only features actually supported by this thermostat."""
        features = ClimateEntityFeature(0)
        modes = self.hvac_modes
        if HVACMode.HEAT in modes or HVACMode.COOL in modes:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if HVACMode.HEAT_COOL in modes:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        if self.fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if self.preset_modes:
            features |= ClimateEntityFeature.PRESET_MODE
        if HVACMode.OFF in modes:
            features |= ClimateEntityFeature.TURN_OFF
        if any(m != HVACMode.OFF for m in modes):
            features |= ClimateEntityFeature.TURN_ON
        return features

    async def async_turn_on(self) -> None:
        """Turn thermostat on to its first non-OFF HVAC mode."""
        for preferred in (HVACMode.HEAT, HVACMode.HEAT_COOL, HVACMode.COOL):
            if preferred in self.hvac_modes:
                await self.async_set_hvac_mode(preferred)
                return

    async def async_turn_off(self) -> None:
        """Turn thermostat off."""
        if HVACMode.OFF in self.hvac_modes:
            await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        c4_climate = self.create_api_object()
        if hvac_mode == HVACMode.HEAT:
            if self._aux_heat_active:
                await c4_climate.set_hvac_mode(CONTROL4_HVAC_MODE_AUX_HEAT)
            else:
                await c4_climate.set_hvac_mode(CONTROL4_HVAC_MODE_HEAT)
        elif hvac_mode in CONTROL4_HVAC_MODES:
            await c4_climate.set_hvac_mode(CONTROL4_HVAC_MODES[hvac_mode])
        else:
            _LOGGER.error("Request for unsupported hvac mode received: %s", hvac_mode)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        if fan_mode in CONTROL4_FAN_MODES:
            await self.create_api_object().set_fan_mode(CONTROL4_FAN_MODES[fan_mode])
        else:
            _LOGGER.error("Request for unsupported fan mode received: %s", fan_mode)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new target hold/preset mode."""
        await self.create_api_object().set_hold_mode(preset_mode)

    async def _set_cool_setpoint(self, temp: float) -> None:
        c4_climate = self.create_api_object()
        if self.target_temperature_step >= 1:
            temp = int(round(temp))
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            await c4_climate.set_cool_setpoint_f(temp)
        else:
            await c4_climate.set_cool_setpoint_c(temp)

    async def _set_heat_setpoint(self, temp: float) -> None:
        c4_climate = self.create_api_object()
        if self.target_temperature_step >= 1:
            temp = int(round(temp))
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            await c4_climate.set_heat_setpoint_f(temp)
        else:
            await c4_climate.set_heat_setpoint_c(temp)

    def _get_setpoint_deadband(self) -> float:
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            res = _to_float(self._thermostat_setup.get(SETUP_SETPOINT_DEADBAND_F))
        else:
            res = _to_float(self._thermostat_setup.get(SETUP_SETPOINT_DEADBAND_C))
        return res if res is not None else MIN_TEMP_RANGE

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature(s)."""
        low_temp = kwargs.get(ATTR_TARGET_TEMP_LOW)
        high_temp = kwargs.get(ATTR_TARGET_TEMP_HIGH)
        temp = kwargs.get(ATTR_TEMPERATURE)
        if self.hvac_mode == HVACMode.HEAT_COOL:
            if low_temp is not None and high_temp is not None:
                deadband = self._get_setpoint_deadband()
                if high_temp - low_temp < deadband:
                    current_high = self.native_target_temperature_high
                    if current_high is not None and abs(high_temp - current_high) < 0.01:
                        high_temp = low_temp + deadband
                    else:
                        low_temp = high_temp - deadband
                await self._set_heat_setpoint(low_temp)
                await self._set_cool_setpoint(high_temp)
        elif self.hvac_mode == HVACMode.COOL and temp is not None:
            await self._set_cool_setpoint(temp)
        elif self.hvac_mode == HVACMode.HEAT and temp is not None:
            await self._set_heat_setpoint(temp)
