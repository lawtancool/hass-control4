"""Platform for Control4 Fan."""

from __future__ import annotations

from functools import cached_property
import logging
from typing import Any

from pyControl4.fan import C4Fan

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)

from . import Control4Entity, get_items_of_category
from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)

CONTROL4_PROXY = "fan"
CONTROL4_CATEGORY = "lights"
DEFAULT_SPEEDS_COUNT = 4


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 fans from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director = entry_data[CONF_DIRECTOR]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID, {})
    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)

    entity_list: list[Control4Fan] = []

    for item in items_of_category:
        # Reset per-item setup attributes so one fan never leaks state into the next!
        setup_attributes: dict[str, Any] = {}
        try:
            if (
                item["type"] != CONTROL4_ENTITY_TYPE
                or item.get("proxy") != CONTROL4_PROXY
            ):
                continue

            item_name = str(item["name"])
            item_id = item["id"]
            item_area = item.get("roomName")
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
            item_device_name = parent_item.get("name") if parent_item else item_name
            item_model = parent_item.get("model") if parent_item else None

            try:
                item_setup_info = await director.get_item_setup(item_id)
                if isinstance(item_setup_info, dict) and isinstance(
                    item_setup_info.get("fan_setup"), dict
                ):
                    setup_attributes = item_setup_info["fan_setup"]
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Fan setup failed for %s: %s", item_id, err)
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = (
            await director_get_entry_variables(hass, entry, item_id) | setup_attributes
        )
        entity_list.append(
            Control4Fan(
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
            )
        )

    if entity_list:
        async_add_entities(entity_list)


class Control4Fan(Control4Entity, FanEntity):  # type: ignore[misc]
    """Control4 fan entity."""

    def create_api_object(self) -> C4Fan:
        """Create a pyControl4 C4Fan using the latest refreshed director."""
        return C4Fan(self.entry_data[CONF_DIRECTOR], self._idx)

    @property
    def _speeds_count(self) -> int:
        raw = self._extra_state_attributes.get("speeds_count")
        try:
            count = int(raw)  # type: ignore[arg-type]
            return count if count > 0 else DEFAULT_SPEEDS_COUNT
        except (TypeError, ValueError):
            return DEFAULT_SPEEDS_COUNT

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update state attributes after receiving a WebSocket update."""
        if message is False:
            self._attr_available = False
        elif isinstance(message, dict) and message.get("evtName") == "OnDataToUI":
            self._attr_available = True
            data = message.get("data")
            if isinstance(data, dict):
                if "fan_state" in data and isinstance(data["fan_state"], dict):
                    fan_data = dict(data["fan_state"])
                    if "current_speed" in fan_data:
                        self._extra_state_attributes["current_speed"] = fan_data.pop(
                            "current_speed"
                        )
                    if "is_reversed" in fan_data:
                        self._extra_state_attributes["directions"] = fan_data.pop(
                            "is_reversed"
                        )
                    await self._data_to_extra_state_attributes(fan_data)
                else:
                    await self._data_to_extra_state_attributes(data)

        self.async_write_ha_state()

    @property
    def speed_count(self) -> int:
        """Return the number of speeds the fan supports."""
        return self._speeds_count

    @property
    def percentage(self) -> int | None:  # type: ignore[override]
        """Return the current speed as a percentage."""
        for key in ("current_speed", "CURRENT_SPEED"):
            raw = self._extra_state_attributes.get(key)
            if raw is not None:
                try:
                    return ranged_value_to_percentage(
                        (1, self._speeds_count), int(raw)
                    )
                except (TypeError, ValueError):
                    return None
        return None

    @property
    def is_on(self) -> bool:
        """Return whether this fan is on or off."""
        for key in ("current_speed", "CURRENT_SPEED"):
            speed = self._extra_state_attributes.get(key)
            if speed is not None:
                try:
                    return int(speed) != 0
                except (TypeError, ValueError):
                    return False
        return False

    @property
    def preset_modes(self) -> list[str]:  # type: ignore[override]
        """Return available preset speed modes."""
        return [str(x) for x in range(0, self._speeds_count + 1)]

    @property
    def preset_mode(self) -> str | None:  # type: ignore[override]
        """Return the current preset mode of this fan."""
        preset = self._extra_state_attributes.get("preset_speed")
        return str(preset) if preset is not None else None

    @cached_property
    def supported_features(self) -> FanEntityFeature:
        """Flag supported features."""
        return (
            FanEntityFeature.PRESET_MODE
            | FanEntityFeature.SET_SPEED
            | FanEntityFeature.TURN_ON
            | FanEntityFeature.TURN_OFF
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the fan on."""
        c4_fan = self.create_api_object()
        if percentage is not None:
            speed = int(
                round(percentage_to_ranged_value((1, self._speeds_count), percentage))
            )
            await c4_fan.set_speed(speed)
        elif preset_mode is not None:
            await c4_fan.set_speed(int(preset_mode))
        else:
            preset = self._extra_state_attributes.get("preset_speed", 0)
            try:
                preset_int = int(preset)
            except (TypeError, ValueError):
                preset_int = 0
            await c4_fan.set_speed(preset_int if preset_int > 0 else 1)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset speed."""
        await self.create_api_object().set_preset(int(preset_mode))

    async def async_set_percentage(self, percentage: int) -> None:
        """Set a percentage speed for the fan."""
        speed = int(
            round(percentage_to_ranged_value((1, self._speeds_count), percentage))
        )
        await self.create_api_object().set_speed(speed)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the fan off."""
        await self.create_api_object().set_speed(0)

    async def async_toggle(self, **kwargs: Any) -> None:
        """Toggle the fan."""
        if self.is_on:
            await self.async_turn_off()
        else:
            await self.async_turn_on()
