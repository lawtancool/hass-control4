"""Platform for Control4 Locks."""

from __future__ import annotations

import logging
from typing import Any

from pyControl4.relay import C4Relay

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity, get_items_of_category
from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import director_get_entry_variables, parse_c4_bool

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "locks"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 locks from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID, {})
    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)

    entity_list: list[Control4Lock] = []

    for item in items_of_category:
        try:
            if item["type"] != CONTROL4_ENTITY_TYPE or not item.get("id"):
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
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)

        if "RelayState" in item_attributes:
            entity_list.append(
                Control4Lock(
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


class Control4Lock(Control4Entity, LockEntity):  # type: ignore[misc]
    """Control4 lock entity."""

    def create_api_object(self) -> C4Relay:
        """Create a pyControl4 C4Relay using the latest refreshed director."""
        return C4Relay(self.entry_data[CONF_DIRECTOR], self._idx)

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update state after receiving a WebSocket push OR reconnect variable refresh."""
        if message is False:
            self._attr_available = False
        elif isinstance(message, dict) and message.get("evtName") == "OnDataToUI":
            self._attr_available = True
            data = message.get("data")
            if isinstance(data, dict):
                if "relay_state" in data and isinstance(data["relay_state"], dict):
                    relay_data = dict(data["relay_state"])
                    current_state = relay_data.pop("current_state", None)
                    if current_state == "CLOSED":
                        self._extra_state_attributes["RelayState"] = 1
                    elif current_state == "OPENED":
                        self._extra_state_attributes["RelayState"] = 0
                    elif current_state is not None:
                        _LOGGER.error("Unknown relay state %s", current_state)
                    await self._data_to_extra_state_attributes(relay_data)
                elif "RelayState" in data:
                    parsed = parse_c4_bool(data["RelayState"])
                    if parsed is not None:
                        self._extra_state_attributes["RelayState"] = 1 if parsed else 0

        self.async_write_ha_state()

    @property
    def is_locked(self) -> bool | None:  # type: ignore[override]
        """Return whether the lock is locked (open relay 0 = locked)."""
        if "RelayState" in self._extra_state_attributes:
            parsed = parse_c4_bool(self._extra_state_attributes["RelayState"])
            if parsed is not None:
                return not parsed
        return None

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the lock."""
        await self.create_api_object().open()

    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the lock."""
        await self.create_api_object().close()
