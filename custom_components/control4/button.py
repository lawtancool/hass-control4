"""Platform for Control4 Buttons (SR-260 Locate & Switched PDU Outlet Cycle)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import resolve_via_device_kwargs
from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import async_send_item_command, call_director_with_retry
from .switch import _extract_pdu_outlets

_LOGGER = logging.getLogger(__name__)

_SR260_LOCATE_SECONDS = 5


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 button entities from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    all_items: list[dict[str, Any]] = entry_data[CONF_DIRECTOR_ALL_ITEMS]
    entities: list[ButtonEntity] = []

    for item in all_items:
        if item.get("type") != CONTROL4_ENTITY_TYPE or not item.get("id"):
            continue
        proxy = str(item.get("proxy", ""))

        if proxy == "control4_sr260":
            entities.append(Control4SR260LocateButton(entry, entry_data, item))
            entities.append(Control4SR260StopBeepButton(entry, entry_data, item))
        elif proxy.startswith("switchedpdu_"):
            item_id = item["id"]
            try:
                commands = await call_director_with_retry(
                    hass, entry, lambda d, i=item_id: d.get_item_commands(i)
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Unable to fetch commands for PDU %s: %s", item_id, err)
                continue
            for outlet_name in _extract_pdu_outlets(commands):
                entities.append(
                    Control4PDUCycleButton(entry, entry_data, item, outlet_name)
                )

    if entities:
        async_add_entities(entities)


class _Control4SR260BaseButton(ButtonEntity):
    """Base button attached to a Control4 SR-260 handheld remote."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        item: dict[str, Any],
    ) -> None:
        self._entry = entry
        self._entry_data = entry_data
        self._item = item
        self._item_id: int = item["id"]
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._item_id))},
            manufacturer=self._item.get("manufacturer") or "Control4",
            model=self._item.get("model") or "SR-260",
            name=self._item.get("name") or f"SR-260 Remote {self._item_id}",
            suggested_area=self._item.get("roomName"),
            **resolve_via_device_kwargs(
                self.hass, self._controller_unique_id, self._entry.entry_id
            ),
        )


class Control4SR260LocateButton(_Control4SR260BaseButton):
    """Beep an SR-260 remote for 5 seconds to locate it."""

    _attr_name = "Locate Remote"
    _attr_device_class = ButtonDeviceClass.IDENTIFY

    def __init__(
        self,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        item: dict[str, Any],
    ) -> None:
        super().__init__(entry, entry_data, item)
        self._attr_unique_id = (
            f"{self._controller_unique_id}_sr260_{self._item_id}_locate"
        )

    async def async_press(self) -> None:
        await async_send_item_command(
            self.hass,
            self._entry,
            self._item_id,
            "BEEP:TIME",
            {"TIME": _SR260_LOCATE_SECONDS},
        )


class Control4SR260StopBeepButton(_Control4SR260BaseButton):
    """Stop an active beep on an SR-260 remote."""

    _attr_name = "Stop Beep"

    def __init__(
        self,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        item: dict[str, Any],
    ) -> None:
        super().__init__(entry, entry_data, item)
        self._attr_unique_id = (
            f"{self._controller_unique_id}_sr260_{self._item_id}_stop_beep"
        )

    async def async_press(self) -> None:
        await async_send_item_command(
            self.hass,
            self._entry,
            self._item_id,
            "BEEP:STOP",
            {},
        )


class Control4PDUCycleButton(ButtonEntity):
    """Power-cycle button (off 10s then on) for a Switched PDU outlet."""

    _attr_has_entity_name = True
    _attr_device_class = ButtonDeviceClass.RESTART
    # Disabled by default to prevent accidental rack power-cycles.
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
        self._pdu_item = pdu_item
        self._pdu_id: int = pdu_item["id"]
        self._outlet_name = outlet_name
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        slug = outlet_name.lower().replace(" ", "_")
        self._attr_name = f"Cycle {outlet_name}"
        self._attr_unique_id = (
            f"{self._controller_unique_id}_pdu_{self._pdu_id}_{slug}_cycle"
        )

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

    async def async_press(self) -> None:
        await async_send_item_command(
            self.hass,
            self._entry,
            self._pdu_id,
            "Outlet Power Control",
            {
                "Outlet": self._outlet_name,
                "Control": "Cycle (off for 10 seconds)",
            },
        )
