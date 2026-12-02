"""Platform for Control4 Switches (Relays & Switched PDUs)."""

from __future__ import annotations

import logging
from typing import Any

from pyControl4.relay import C4Relay

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity, resolve_via_device_kwargs
from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import (
    async_send_item_command,
    call_director_with_retry,
    director_get_entry_variables,
    parse_c4_bool,
)

_LOGGER = logging.getLogger(__name__)

CONTROL4_RELAY_PROXY_TYPES = {
    "relaysingle_relay_c4": "Basic Relay",
    "cardaccess_wirelessrelay": "Wireless Relay",
    "relaysingle_electronicgate_c4": "Electronic Gate Relay",
}


def _extract_pdu_outlets(commands: Any) -> list[str]:
    """Extract outlet names from a switched PDU's 'Outlet Power Control' command."""
    if not isinstance(commands, list):
        return []
    for cmd in commands:
        if not isinstance(cmd, dict) or cmd.get("command") != "Outlet Power Control":
            continue
        for param in cmd.get("params") or []:
            if isinstance(param, dict) and param.get("name") == "Outlet":
                items = param.get("items")
                if isinstance(items, list):
                    return [str(x) for x in items if x]
    return []


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 relay and switched PDU switches from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director_all_items = entry_data[CONF_DIRECTOR_ALL_ITEMS]

    entity_list: list[SwitchEntity] = []

    for item in director_all_items:
        if item.get("type") != CONTROL4_ENTITY_TYPE or not item.get("id"):
            continue
        item_proxy = str(item.get("proxy", ""))

        # Standard Control4 relay switches
        if item_proxy in CONTROL4_RELAY_PROXY_TYPES:
            try:
                item_name = str(item["name"])
                item_id = item["id"]
                item_area = item.get("roomName")
                item_parent_id = item["parentId"]
                item_manufacturer = item.get("manufacturer")
                item_device_name = item.get("name")
                item_model = item.get("model")
            except KeyError:
                _LOGGER.exception(
                    "Unknown device properties received from Control4: %s", item
                )
                continue

            item_attributes = await director_get_entry_variables(hass, entry, item_id)
            if "RelayState" in item_attributes:
                entity_list.append(
                    Control4Switch(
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
                        item_proxy,
                    )
                )

        # Switched IP PDUs (e.g. Aten PE6108) exposing Outlet Power Control
        elif item_proxy.startswith("switchedpdu_"):
            item_id = item["id"]
            try:
                commands = await call_director_with_retry(
                    hass, entry, lambda d, i=item_id: d.get_item_commands(i)
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Unable to fetch commands for PDU %s: %s", item_id, err)
                continue
            for outlet_name in _extract_pdu_outlets(commands):
                entity_list.append(
                    Control4PDUOutletSwitch(
                        entry,
                        entry_data,
                        item,
                        outlet_name,
                    )
                )

    if entity_list:
        async_add_entities(entity_list)


class Control4Switch(Control4Entity, SwitchEntity):
    """Control4 relay switch entity."""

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
        proxy_type: str,
    ) -> None:
        """Initialize Control4 switch entity."""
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
        self._proxy_type = proxy_type
        self._attr_available = True
        if "RelayState" in self._extra_state_attributes:
            self._attr_is_on = bool(
                parse_c4_bool(self._extra_state_attributes["RelayState"])
            )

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
                        self._attr_is_on = True
                    elif current_state == "OPENED":
                        self._extra_state_attributes["RelayState"] = 0
                        self._attr_is_on = False
                    elif current_state is not None:
                        _LOGGER.error("Unknown relay state %s", current_state)
                    await self._data_to_extra_state_attributes(relay_data)
                elif "RelayState" in data:
                    parsed = parse_c4_bool(data["RelayState"])
                    if parsed is not None:
                        self._extra_state_attributes["RelayState"] = 1 if parsed else 0
                        self._attr_is_on = parsed

        self.async_write_ha_state()

    @property
    def is_on(self) -> bool | None:
        """Return whether the switch is on."""
        return self._attr_is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on (close relay); never open on error."""
        await self.create_api_object().close()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off (open relay)."""
        await self.create_api_object().open()

    async def async_toggle(self, **kwargs: Any) -> None:
        """Toggle relay."""
        await self.create_api_object().toggle()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        attrs = super().extra_state_attributes
        attrs["proxy_type"] = self._proxy_type
        attrs["proxy_type_name"] = CONTROL4_RELAY_PROXY_TYPES.get(
            self._proxy_type, "Unknown"
        )
        return attrs


class Control4PDUOutletSwitch(SwitchEntity):
    """Assumed-state outlet switch for a Control4 IP Switched PDU (e.g. Aten PE6108)."""

    _attr_has_entity_name = True
    _attr_assumed_state = True
    _attr_should_poll = False
    _attr_device_class = SwitchDeviceClass.OUTLET
    # Disabled by default so critical rack outlets are only enabled intentionally.
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        pdu_item: dict[str, Any],
        outlet_name: str,
    ) -> None:
        self._entry = entry
        self._entry_data = entry_data
        self._pdu_id: int = pdu_item["id"]
        self._pdu_item = pdu_item
        self._outlet_name = outlet_name
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        slug = outlet_name.lower().replace(" ", "_")
        self._attr_name = outlet_name
        self._attr_unique_id = f"{self._controller_unique_id}_pdu_{self._pdu_id}_{slug}"
        self._attr_is_on: bool | None = None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._pdu_id))},
            manufacturer=self._pdu_item.get("manufacturer") or "Control4",
            model=self._pdu_item.get("model") or self._pdu_item.get("proxy"),
            name=self._pdu_item.get("name") or f"Switched PDU {self._pdu_id}",
            suggested_area=self._pdu_item.get("roomName"),
            **resolve_via_device_kwargs(
                self.hass, self._controller_unique_id, self._entry.entry_id
            ),
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        await async_send_item_command(
            self.hass,
            self._entry,
            self._pdu_id,
            "Outlet Power Control",
            {"Outlet": self._outlet_name, "Control": "On"},
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await async_send_item_command(
            self.hass,
            self._entry,
            self._pdu_id,
            "Outlet Power Control",
            {"Outlet": self._outlet_name, "Control": "Off"},
        )
        self._attr_is_on = False
        self.async_write_ha_state()
