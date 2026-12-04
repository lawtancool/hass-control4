"""Platform for Control4 Covers (blinds/shades)."""

from __future__ import annotations

import logging
from typing import Any

from pyControl4.blind import C4Blind

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity
from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import director_get_entry_variables, parse_c4_bool

_LOGGER = logging.getLogger(__name__)

_COVER_PROXY_SUBSTRINGS = (
    "shade",
    "blind",
    "windowcover",
    "curtain",
    "drap",
)


def _is_cover_proxy(proxy_value: str | None) -> bool:
    if not proxy_value or not isinstance(proxy_value, str):
        return False
    p = proxy_value.lower()
    return any(s in p for s in _COVER_PROXY_SUBSTRINGS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 covers from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    all_items: list[dict[str, Any]] = entry_data[CONF_DIRECTOR_ALL_ITEMS]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID) or {
        item.get("id"): item for item in all_items if "id" in item
    }

    cover_items = [
        item
        for item in all_items
        if item.get("type") == CONTROL4_ENTITY_TYPE
        and item.get("id")
        and _is_cover_proxy(item.get("proxy"))
    ]

    entity_list: list[Control4Cover] = []
    for item in cover_items:
        try:
            item_name = str(item["name"])
            item_id = item["id"]
            item_area = item.get("roomName")
            item_parent_id = item["parentId"]

            parent = items_by_id.get(item_parent_id)
            item_manufacturer = parent.get("manufacturer") if parent else None
            item_device_name = parent.get("name") if parent else item_name
            item_model = parent.get("model") if parent else None
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)
        entity_list.append(
            Control4Cover(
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


class Control4Cover(Control4Entity, CoverEntity):  # type: ignore[misc]
    """Control4 cover (blinds/shades) entity with real position when supported."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        has_level = any(
            k in self._extra_state_attributes for k in ("Level", "LEVEL")
        )
        has_state = has_level or any(
            k in self._extra_state_attributes
            for k in ("Fully Closed", "FULLY CLOSED", "Open", "OPEN")
        )
        self._has_position = has_level
        self._attr_assumed_state = not has_state
        features = (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
        )
        if self._has_position:
            features |= CoverEntityFeature.SET_POSITION
        self._attr_supported_features = features

    def create_api_object(self) -> C4Blind:
        """Create a pyControl4 C4Blind using the latest refreshed director."""
        return C4Blind(self.entry_data[CONF_DIRECTOR], self._idx)

    @property
    def current_cover_position(self) -> int | None:  # type: ignore[override]
        """Return cover position (0=closed, 100=open) when available."""
        for key in ("Level", "LEVEL"):
            raw = self._extra_state_attributes.get(key)
            if raw is not None:
                try:
                    return max(0, min(100, int(round(float(raw)))))
                except (TypeError, ValueError):
                    pass
        return None

    @property
    def is_closed(self) -> bool | None:  # type: ignore[override]
        """Return True if the cover is closed, False if open, None if unknown."""
        for key in ("Fully Closed", "FULLY CLOSED"):
            if key in self._extra_state_attributes:
                parsed = parse_c4_bool(self._extra_state_attributes[key])
                if parsed is not None:
                    return parsed
        pos = self.current_cover_position
        if pos is not None:
            return pos == 0
        for key in ("Open", "OPEN"):
            if key in self._extra_state_attributes:
                parsed = parse_c4_bool(self._extra_state_attributes[key])
                if parsed is not None:
                    return not parsed
        return None

    @property
    def is_opening(self) -> bool | None:  # type: ignore[override]
        stopped = parse_c4_bool(
            self._extra_state_attributes.get("Stopped")
            or self._extra_state_attributes.get("STOPPED")
        )
        if stopped is True:
            return False
        for key in ("Opening", "OPENING"):
            if key in self._extra_state_attributes:
                return parse_c4_bool(self._extra_state_attributes[key])
        return None

    @property
    def is_closing(self) -> bool | None:  # type: ignore[override]
        stopped = parse_c4_bool(
            self._extra_state_attributes.get("Stopped")
            or self._extra_state_attributes.get("STOPPED")
        )
        if stopped is True:
            return False
        for key in ("Closing", "CLOSING"):
            if key in self._extra_state_attributes:
                return parse_c4_bool(self._extra_state_attributes[key])
        return None

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self.create_api_object().open()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        await self.create_api_object().close()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position (0-100)."""
        if not self._has_position or ATTR_POSITION not in kwargs:
            return
        await self.create_api_object().set_level_target(int(kwargs[ATTR_POSITION]))

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self.create_api_object().stop()
