"""Platform for Control4 Lights."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from pyControl4.light import C4Light

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_TRANSITION,
    ATTR_XY_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from . import Control4Entity, get_items_of_category
from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
    LIGHT_SETUP_CONCURRENCY,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "lights"
CONTROL4_BRIGHTNESS_SCALE = (1, 100)
CONTROL4_COLOR_MODE_CCT = 1
CONTROL4_COLOR_MODE_XY = 0


def _to_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return float(value) if isinstance(value, bool) else None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 lights from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID, {})
    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)
    setup_sem = asyncio.Semaphore(LIGHT_SETUP_CONCURRENCY)

    entity_list: list[Control4Light] = []

    for item in items_of_category:
        try:
            if (
                item["type"] != CONTROL4_ENTITY_TYPE
                or not item.get("id")
                or item.get("proxy") == "fan"
            ):
                continue

            item_name = str(item["name"])
            item_id = item["id"]
            item_area = item.get("roomName")
            item_parent_id = item["parentId"]

            # Search all Director items first (fixes switches like light_hwqs_lutron_switch
            # whose parent device has categories=[] and is absent from items_of_category).
            parent_item = items_by_id.get(item_parent_id)
            if parent_item is None:
                parent_item = next(
                    (p for p in items_of_category if p.get("id") == item_parent_id),
                    None,
                )
            item_manufacturer = (
                parent_item.get("manufacturer") if parent_item else item.get("manufacturer")
            )
            item_device_name = (
                parent_item.get("name") if parent_item else item_name
            )
            item_model = (
                parent_item.get("model") if parent_item else item.get("model")
            )
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)

        entity_list.append(
            Control4Light(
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
                setup_sem,
            )
        )

    if entity_list:
        async_add_entities(entity_list)


class Control4Light(Control4Entity, LightEntity):  # type: ignore[misc]
    """Control4 light entity."""

    def __init__(
        self,
        entry_data: dict,
        entry: ConfigEntry,
        name: str,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_parent_id: int,
        device_area: str | None,
        device_attributes: dict,
        setup_sem: asyncio.Semaphore | None = None,
    ) -> None:
        super().__init__(
            entry_data,
            entry,
            name,
            idx,
            device_name,
            device_manufacturer,
            device_model,
            device_parent_id,
            device_area,
            device_attributes,
        )
        self._setup_sem = setup_sem or asyncio.Semaphore(LIGHT_SETUP_CONCURRENCY)
        self._supports_color: bool = False
        self._supports_ct: bool = False
        self._ct_min: int | None = None
        self._ct_max: int | None = None
        self._rate_min: int | None = None
        self._rate_max: int | None = None
        self._effects_by_name: dict[str, dict[str, Any]] = {}
        self._current_effect: str | None = None

        self._attr_supported_color_modes = (
            {ColorMode.BRIGHTNESS} if self._is_dimmer else {ColorMode.ONOFF}
        )
        self._attr_color_mode = (
            ColorMode.BRIGHTNESS if self._is_dimmer else ColorMode.ONOFF
        )
        self._attr_min_color_temp_kelvin = None
        self._attr_max_color_temp_kelvin = None

    def create_api_object(self) -> C4Light:
        """Create a pyControl4 C4Light using the latest refreshed director."""
        return C4Light(self.entry_data[CONF_DIRECTOR], self._idx)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        director = self.entry_data.get(CONF_DIRECTOR)
        if not director:
            return

        try:
            async with self._setup_sem:
                resp = await director.get_item_setup(self._idx)

            setup = resp.get("setup", resp) if isinstance(resp, dict) else {}
            if isinstance(setup, str):
                setup = json.loads(setup)
            if not isinstance(setup, dict):
                setup = {}

            self._supports_color = bool(setup.get("supports_color"))
            self._supports_ct = bool(
                setup.get("supports_color_correlated_temperature")
            )

            colors = setup.get("colors") or {}
            if isinstance(colors, dict):
                if self._supports_ct:
                    self._ct_min = colors.get("color_correlated_temperature_min") or None
                    self._ct_max = colors.get("color_correlated_temperature_max") or None
                    if self._ct_min is not None:
                        self._attr_min_color_temp_kelvin = int(self._ct_min)
                    if self._ct_max is not None:
                        self._attr_max_color_temp_kelvin = int(self._ct_max)

                self._rate_min = colors.get("color_rate_min")
                self._rate_max = colors.get("color_rate_max")

                presets = colors.get("color") or []
                if isinstance(presets, dict):
                    presets = [presets]
                for pr in presets:
                    if isinstance(pr, dict) and pr.get("name"):
                        self._effects_by_name[str(pr["name"])] = pr

            modes: set[ColorMode] = set()
            if self._supports_color:
                modes.add(ColorMode.XY)
            if self._supports_ct:
                modes.add(ColorMode.COLOR_TEMP)
            if self._is_dimmer and not modes:
                modes.add(ColorMode.BRIGHTNESS)
            if not modes:
                modes = {ColorMode.ONOFF}
            self._attr_supported_color_modes = modes

            if ColorMode.XY in modes:
                self._attr_color_mode = ColorMode.XY
            elif ColorMode.COLOR_TEMP in modes:
                self._attr_color_mode = ColorMode.COLOR_TEMP
            elif ColorMode.BRIGHTNESS in modes:
                self._attr_color_mode = ColorMode.BRIGHTNESS
            else:
                self._attr_color_mode = ColorMode.ONOFF

        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("get_item_setup failed for %s: %s", self._idx, exc)

        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:  # type: ignore[override]
        """Return whether this light is on or off."""
        attrs = self.extra_state_attributes
        for key in ("LIGHT_LEVEL", "Brightness Percent", "LIGHT_STATE", "CURRENT_POWER"):
            if key in attrs:
                val = _to_number(attrs.get(key))
                if val is not None:
                    return val > 0
        return False

    @property
    def brightness(self) -> int | None:  # type: ignore[override]
        """Return the brightness of this light between 0..255."""
        attrs = self.extra_state_attributes
        for key in ("LIGHT_LEVEL", "Brightness Percent"):
            if key in attrs:
                val = _to_number(attrs.get(key))
                if val is not None:
                    return value_to_brightness(CONTROL4_BRIGHTNESS_SCALE, val)
        return None

    @property
    def color_temp_kelvin(self) -> int | None:
        attrs = self.extra_state_attributes
        mode = attrs.get("light_color_current_color_mode")
        cct = attrs.get("light_color_current_color_correlated_temperature")
        try:
            if (
                mode is not None
                and int(mode) == CONTROL4_COLOR_MODE_CCT
                and cct is not None
            ):
                return int(cct)
        except (TypeError, ValueError):
            pass
        return None

    @property
    def min_color_temp_kelvin(self) -> int | None:  # type: ignore[override]
        if self._ct_min is not None:
            return int(self._ct_min)
        return self._attr_min_color_temp_kelvin

    @property
    def max_color_temp_kelvin(self) -> int | None:  # type: ignore[override]
        if self._ct_max is not None:
            return int(self._ct_max)
        return self._attr_max_color_temp_kelvin

    @property
    def effect(self) -> str | None:  # type: ignore[override]
        return self._current_effect

    @property
    def effect_list(self) -> list[str] | None:  # type: ignore[override]
        return sorted(self._effects_by_name) or None

    @property
    def supported_features(self) -> LightEntityFeature:  # type: ignore[override]
        features = LightEntityFeature(0)
        if self._is_dimmer or self._supports_color or self._supports_ct:
            features |= LightEntityFeature.TRANSITION
        if self._effects_by_name:
            features |= LightEntityFeature.EFFECT
        return features

    @property
    def _is_dimmer(self) -> bool:
        attrs = self.extra_state_attributes
        return "LIGHT_LEVEL" in attrs or "Brightness Percent" in attrs

    @property
    def color_mode(self) -> ColorMode | None:  # type: ignore[override]
        attrs = self.extra_state_attributes
        mode = attrs.get("light_color_current_color_mode")
        try:
            mode_i = int(mode)  # type: ignore[arg-type]
            if mode_i == CONTROL4_COLOR_MODE_CCT and self._supports_ct:
                return ColorMode.COLOR_TEMP
            if mode_i == CONTROL4_COLOR_MODE_XY and self._supports_color:
                return ColorMode.XY
        except (ValueError, TypeError):
            pass
        if self._attr_color_mode in (self._attr_supported_color_modes or set()):
            return self._attr_color_mode
        return ColorMode.UNKNOWN

    @property
    def xy_color(self) -> tuple[float, float] | None:  # type: ignore[override]
        attrs = self.extra_state_attributes
        x = _to_number(attrs.get("light_color_current_x"))
        y = _to_number(attrs.get("light_color_current_y"))
        if x is not None and y is not None:
            return (x, y)
        return None

    def _to_rate_ms(self, transition: float | int | None) -> int | None:
        if transition is None:
            return None
        try:
            rate = int(float(transition) * 1000)
        except (TypeError, ValueError):
            return None
        if self._rate_min is not None:
            rate = max(rate, int(self._rate_min))
        if self._rate_max is not None:
            rate = min(rate, int(self._rate_max))
        return max(0, rate)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, applying color/CCT/effect AND brightness when provided."""
        c4_light = self.create_api_object()
        transition_length = self._to_rate_ms(kwargs.get(ATTR_TRANSITION))
        sent_color_cmd = False

        effect = kwargs.get(ATTR_EFFECT)
        if effect and effect in self._effects_by_name:
            preset = self._effects_by_name[effect]
            ct = preset.get("color_correlated_temperature")
            if isinstance(ct, (int, float)) and ct > 0 and self._supports_ct:
                ct_i = int(ct)
                if self._ct_min is not None:
                    ct_i = max(ct_i, int(self._ct_min))
                if self._ct_max is not None:
                    ct_i = min(ct_i, int(self._ct_max))
                await c4_light.set_color_temperature(ct_i, rate=transition_length)
                self._attr_color_mode = ColorMode.COLOR_TEMP
                sent_color_cmd = True
            else:
                x = preset.get("color_x")
                y = preset.get("color_y")
                if (
                    self._supports_color
                    and isinstance(x, (int, float))
                    and isinstance(y, (int, float))
                ):
                    await c4_light.set_color_xy(
                        float(x), float(y), rate=transition_length
                    )
                    self._attr_color_mode = ColorMode.XY
                    sent_color_cmd = True
            self._current_effect = effect
        elif ATTR_XY_COLOR in kwargs and self._supports_color:
            x, y = kwargs[ATTR_XY_COLOR]
            await c4_light.set_color_xy(float(x), float(y), rate=transition_length)
            self._current_effect = None
            self._attr_color_mode = ColorMode.XY
            sent_color_cmd = True
        elif ATTR_COLOR_TEMP_KELVIN in kwargs and self._supports_ct:
            ct_i = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            if self._ct_min is not None:
                ct_i = max(ct_i, int(self._ct_min))
            if self._ct_max is not None:
                ct_i = min(ct_i, int(self._ct_max))
            await c4_light.set_color_temperature(ct_i, rate=transition_length)
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._current_effect = None
            sent_color_cmd = True

        # Always apply brightness when requested (even alongside color/CCT/effect),
        # or turn the light on if no color command was issued or the light is off.
        if self._is_dimmer:
            if ATTR_BRIGHTNESS in kwargs:
                level = round(
                    brightness_to_value(
                        CONTROL4_BRIGHTNESS_SCALE, kwargs[ATTR_BRIGHTNESS]
                    )
                )
                await c4_light.ramp_to_level(level, transition_length or 0)
            elif not sent_color_cmd or not self.is_on:
                await c4_light.ramp_to_level(100, transition_length or 0)
        elif not sent_color_cmd or not self.is_on:
            await c4_light.set_level(100)

        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        c4_light = self.create_api_object()
        transition_length = self._to_rate_ms(kwargs.get(ATTR_TRANSITION))
        if self._is_dimmer:
            await c4_light.ramp_to_level(0, transition_length or 0)
        else:
            await c4_light.set_level(0)
