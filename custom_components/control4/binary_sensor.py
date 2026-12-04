"""Platform for Control4 Binary Sensor."""

from __future__ import annotations

from functools import cached_property
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity, get_items_of_category, resolve_via_device_kwargs
from .alarm_zone import async_setup_alarm_zones
from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONF_WS_CONNECTED,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
    SIGNAL_CONNECTION_STATE,
)
from .director_utils import director_get_entry_variables, parse_c4_bool

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "sensors"
CONTROL4_CONTROL_TYPE = "control4_contactsingle"
CONTROL4_SENSOR_VAR = "ContactState"

CONTROL4_DOOR_PROXY = "contactsingle_doorcontactsensor_c4"
CONTROL4_WINDOW_PROXY = "contactsingle_windowcontactsensor_c4"
CONTROL4_MOTION_PROXY = "contactsingle_motionsensor_c4"
CONTROL4_GARAGE_DOOR_PROXY = "relaycontact_garagedoor_c4"

# Proxy types handled as switches/locks instead of binary sensors
CONTROL4_RELAY_PROXY_TYPES = {
    "relaysingle_relay_c4",
    "relaysingle_doorlock_c4",
    "cardaccess_wirelessrelay",
    "relaysingle_electronicgate_c4",
}

CONTROL4_PROXY_MAPPING = {
    CONTROL4_DOOR_PROXY: BinarySensorDeviceClass.DOOR,
    CONTROL4_WINDOW_PROXY: BinarySensorDeviceClass.WINDOW,
    CONTROL4_MOTION_PROXY: BinarySensorDeviceClass.MOTION,
    CONTROL4_GARAGE_DOOR_PROXY: BinarySensorDeviceClass.GARAGE_DOOR,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 binary sensors from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director_all_items = entry_data[CONF_DIRECTOR_ALL_ITEMS]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID) or {
        item["id"]: item for item in director_all_items if "id" in item
    }

    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)
    _LOGGER.debug("Found %d items in sensors category", len(items_of_category))

    # Include garage door sensors not already listed in sensors category
    existing_ids = {item["id"] for item in items_of_category if "id" in item}
    garage_door_sensors = [
        item
        for item in director_all_items
        if item.get("proxy") == CONTROL4_GARAGE_DOOR_PROXY
        and item.get("id") not in existing_ids
    ]
    items_of_category = [*items_of_category, *garage_door_sensors]

    entity_list: list[BinarySensorEntity] = [
        Control4WebsocketConnectivitySensor(entry, entry_data)
    ]
    seen_ids: set[str] = set()

    for item in items_of_category:
        try:
            if item["type"] != CONTROL4_ENTITY_TYPE or not item.get("id"):
                continue
            item_proxy = item.get("proxy", "")
            if item_proxy in CONTROL4_RELAY_PROXY_TYPES:
                _LOGGER.debug("Skipping relay device: %s", item_proxy)
                continue

            item_name = str(item["name"])
            item_id = item["id"]
            item_area = item.get("roomName")
            item_parent_id = item["parentId"]

            # Preserve exact existing unique_id format so HA entity_ids never change
            unique_id = f"{entry.entry_id}_{item_id}_{item_proxy}_{item_name}"
            if unique_id in seen_ids:
                _LOGGER.warning(
                    "Duplicate unique ID detected for %s, skipping", item_name
                )
                continue
            seen_ids.add(unique_id)

            parent_item = items_by_id.get(item_parent_id)
            item_manufacturer = (
                parent_item.get("manufacturer") if parent_item else item.get("manufacturer")
            )
            item_device_name = (
                parent_item.get("name")
                if parent_item and parent_item.get("typeName") != "room"
                else item_name
            )
            item_model = (
                parent_item.get("model") if parent_item else item.get("model")
            )

            item_device_class = CONTROL4_PROXY_MAPPING.get(
                item_proxy, BinarySensorDeviceClass.OPENING
            )
        except KeyError:
            _LOGGER.warning(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)
        _LOGGER.debug("Device attributes for %s: %s", item_name, item_attributes)

        entity_list.append(
            Control4BinarySensor(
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
                item_device_class,
                None,
                item_proxy,
                unique_id,
            )
        )

    async_add_entities(entity_list)
    await async_setup_alarm_zones(hass, entry, async_add_entities)


class Control4BinarySensor(Control4Entity, BinarySensorEntity):  # type: ignore[misc]
    """Control4 binary sensor entity."""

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
        device_class: BinarySensorDeviceClass,
        alarm_zone_id: int | None,
        proxy_type: str,
        unique_id: str,
    ) -> None:
        """Initialize Control4 binary sensor entity."""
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
        self._device_class = device_class
        self._proxy_type = proxy_type
        self._extra_state_attributes["alarm_zone_id"] = alarm_zone_id
        self._attr_available = True
        self._attr_unique_id = unique_id

        # Initialize state safely using parse_c4_bool (handles "0"/"1"/0/1/bool)
        if "ContactState" in self._extra_state_attributes:
            parsed = parse_c4_bool(self._extra_state_attributes["ContactState"])
            if parsed is not None:
                self._extra_state_attributes["ContactState"] = parsed
        elif "RelayState" in self._extra_state_attributes:
            parsed = parse_c4_bool(self._extra_state_attributes["RelayState"])
            if parsed is not None:
                self._extra_state_attributes["ContactState"] = parsed

        verified = parse_c4_bool(self._extra_state_attributes.get("StateVerified", True))
        self._extra_state_attributes["StateVerified"] = (
            True if verified is None else verified
        )

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update state after receiving a WebSocket push OR reconnect variable refresh."""
        if message is False:
            self._attr_available = False
        elif isinstance(message, dict) and message.get("evtName") == "OnDataToUI":
            self._attr_available = True
            data = message.get("data")
            if isinstance(data, dict):
                if "zone_state" in data and isinstance(data["zone_state"], dict):
                    zone_data = dict(data["zone_state"])
                    is_open = zone_data.pop("is_open", None)
                    if is_open is not None:
                        self._extra_state_attributes["ContactState"] = not bool(is_open)
                    if "time" in message:
                        self._extra_state_attributes["LastActionTime"] = message["time"]

                if "contact_state" in data and isinstance(data["contact_state"], dict):
                    contact_data = dict(data["contact_state"])
                    if "current_state" in contact_data:
                        self._extra_state_attributes["ContactState"] = (
                            contact_data.pop("current_state") == "CLOSED"
                        )
                    if "is_verified" in contact_data:
                        self._extra_state_attributes["StateVerified"] = bool(
                            contact_data.pop("is_verified")
                        )
                    if "time" in message:
                        self._extra_state_attributes["LastActionTime"] = message["time"]
                    await self._data_to_extra_state_attributes(contact_data)

                if "relay_state" in data and isinstance(data["relay_state"], dict):
                    relay_data = dict(data["relay_state"])
                    if "current_state" in relay_data:
                        self._extra_state_attributes["ContactState"] = (
                            relay_data.pop("current_state") == "CLOSED"
                        )
                    if "is_verified" in relay_data:
                        self._extra_state_attributes["StateVerified"] = bool(
                            relay_data.pop("is_verified")
                        )
                    if "time" in message:
                        self._extra_state_attributes["LastActionTime"] = message["time"]
                    await self._data_to_extra_state_attributes(relay_data)

                # Handle variable-refresh dicts emitted on WebSocket reconnect!
                if "ContactState" in data:
                    parsed = parse_c4_bool(data["ContactState"])
                    if parsed is not None:
                        self._extra_state_attributes["ContactState"] = parsed
                elif "RelayState" in data:
                    parsed = parse_c4_bool(data["RelayState"])
                    if parsed is not None:
                        self._extra_state_attributes["ContactState"] = parsed

                if "StateVerified" in data:
                    parsed_verified = parse_c4_bool(data["StateVerified"])
                    if parsed_verified is not None:
                        self._extra_state_attributes["StateVerified"] = parsed_verified

        _LOGGER.debug(
            "Updated state for %s: %s", self.name, self._extra_state_attributes
        )
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool | None:  # type: ignore[override]
        """Return True if the sensor is open/triggered (Control4 ContactState=False/0)."""
        if "ContactState" in self._extra_state_attributes:
            parsed = parse_c4_bool(self._extra_state_attributes["ContactState"])
            if parsed is not None:
                return not parsed
        _LOGGER.warning(
            "ContactState not found in extra_state_attributes: %s",
            str(self._extra_state_attributes),
        )
        return False

    @cached_property
    def device_class(self) -> BinarySensorDeviceClass:
        """Return the binary sensor device class."""
        return self._device_class

    @property
    def device_info(self) -> DeviceInfo:  # type: ignore[override]
        """Attach standalone contact sensors to a clean per-sensor device in HA."""
        return DeviceInfo(
            identifiers={(DOMAIN, f"sensor_{self._idx}")},
            manufacturer=self._device_manufacturer or "Control4",
            model=self._device_model or self._proxy_type,
            name=self._attr_name,
            suggested_area=self._device_area,
            **resolve_via_device_kwargs(
                self.hass, self._controller_unique_id, self.entry.entry_id
            ),
        )


class Control4WebsocketConnectivitySensor(BinarySensorEntity):
    """Diagnostic connectivity sensor tracking Control4 Director WebSocket health."""

    _attr_has_entity_name = True
    _attr_name = "WebSocket Connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, entry_data: dict[str, Any]) -> None:
        self._entry = entry
        self._entry_data = entry_data
        controller_uid = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._attr_unique_id = f"{controller_uid}_websocket_connected"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, controller_uid)})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CONNECTION_STATE.format(entry_id=self._entry.entry_id),
                self._handle_connection_update,
            )
        )

    @callback
    def _handle_connection_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool(self._entry_data.get(CONF_WS_CONNECTED, False))
