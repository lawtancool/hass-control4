"""Expose Control4 alarm zones as optional, read-only binary sensors."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_WEBSOCKET,
    DEFAULT_ALARM_ZONE_RESYNC_SEC,
    DOMAIN,
)
from .director_utils import call_director_with_retry

_LOGGER = logging.getLogger(__name__)

# Texecom / Control4 security panel zone type -> HA device class mapping
_ZONE_TYPE_DEVICE_CLASS: dict[int, BinarySensorDeviceClass] = {
    1: BinarySensorDeviceClass.DOOR,
    2: BinarySensorDeviceClass.DOOR,
    3: BinarySensorDeviceClass.WINDOW,
    5: BinarySensorDeviceClass.MOTION,
    6: BinarySensorDeviceClass.VIBRATION,
    7: BinarySensorDeviceClass.SMOKE,
    8: BinarySensorDeviceClass.SAFETY,
}


def zone_rows(setup: Any) -> dict[int, dict[str, Any]]:
    """Index valid zone records; a missing state must never mean clear."""
    if not isinstance(setup, dict):
        return {}
    rows = setup.get("panel_setup", {}).get("all_zones", {}).get("zone_info", [])
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return {}
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            zone_id = int(row["id"])
        except (KeyError, ValueError, TypeError):
            continue
        result[zone_id] = dict(row)
    return result


def zone_open(row: dict[str, Any] | None) -> bool | None:
    """Return explicit open state bool or None when unknown."""
    value = row.get("open") if isinstance(row, dict) else None
    return value if isinstance(value, bool) else None


def parse_zone_event(message: Any) -> tuple[int, bool] | None:
    """Extract ``(zone_id, is_open)`` from an ``OnDataToUI`` zone_state event."""
    if not isinstance(message, dict) or message.get("evtName") != "OnDataToUI":
        return None
    data = message.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("zone_state"), dict):
        return None
    zone = data["zone_state"]
    try:
        zone_id = int(zone.get("id"))  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return None
    value = zone.get("is_open")
    if not isinstance(value, bool):
        return None
    return (zone_id, value)


def zone_event(message: Any, zone_id: int) -> bool | None:
    """Return a matching zone's explicit state without modifying the event."""
    parsed = parse_zone_event(message)
    if parsed is None or parsed[0] != zone_id:
        return None
    return parsed[1]


class Control4AlarmZoneCoordinator(DataUpdateCoordinator[dict[int, dict[str, Any]]]):
    """Single panel-level coordinator + single WebSocket subscription for all zones."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        panel: dict[str, Any],
    ) -> None:
        self._entry = entry
        self._entry_data = entry_data
        self._panel = panel
        self._panel_id: int = panel["id"]
        self._callback_ids: set[int] = {panel["id"]}
        if panel.get("parentId"):
            self._callback_ids.add(panel["parentId"])
        self.ws_disconnected: bool = False
        self._subscribed: bool = False

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Control4 panel {self._panel_id} zones",
            update_method=self._async_refresh_zones,
            update_interval=timedelta(seconds=DEFAULT_ALARM_ZONE_RESYNC_SEC),
        )

    async def _async_refresh_zones(self) -> dict[int, dict[str, Any]]:
        try:
            setup = await call_director_with_retry(
                self.hass,
                self._entry,
                lambda d: d.get_item_setup(self._panel_id),
            )
            return zone_rows(setup)
        except Exception as error:  # noqa: BLE001
            raise UpdateFailed("Unable to read Control4 alarm zones") from error

    def async_subscribe_websocket(self) -> None:
        """Attach ONE WebSocket callback per panel (shared by all zone entities)."""
        if self._subscribed:
            return
        websocket = self._entry_data[CONF_WEBSOCKET]
        for item_id in self._callback_ids:
            websocket.add_item_callback(item_id, self._handle_ws_message)
        self._subscribed = True

    def async_unsubscribe_websocket(self) -> None:
        """Detach the panel-level WebSocket callback on unload."""
        if not self._subscribed:
            return
        websocket = self._entry_data.get(CONF_WEBSOCKET)
        if websocket is not None:
            for item_id in self._callback_ids:
                websocket.remove_item_callback(item_id, self._handle_ws_message)
        self._subscribed = False

    async def _handle_ws_message(self, _device: int, message: Any) -> None:
        if message is False:
            # Mark zones unavailable cleanly without logging ERROR tracebacks
            if not self.ws_disconnected:
                self.ws_disconnected = True
                self.async_update_listeners()
            return

        if self.ws_disconnected:
            self.ws_disconnected = False
            # Re-sync full zone table once after reconnect
            await self.async_request_refresh()

        parsed = parse_zone_event(message)
        if parsed is None:
            return
        zone_id, is_open = parsed
        rows = dict(self.data or {})
        rows[zone_id] = {**rows.get(zone_id, {}), "id": zone_id, "open": is_open}
        self.async_set_updated_data(rows)


async def async_setup_alarm_zones(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up optional alarm-zone binary sensors for every security panel."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    panels = {
        item["id"]: item
        for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]
        if item.get("type") == 7 and item.get("proxy") == "securitypanel"
    }
    entities: list[Control4AlarmZone] = []
    for panel in panels.values():
        coordinator = Control4AlarmZoneCoordinator(hass, entry, entry_data, panel)
        await coordinator.async_refresh()
        if not coordinator.last_update_success or not coordinator.data:
            continue
        coordinator.async_subscribe_websocket()
        entry.async_on_unload(coordinator.async_unsubscribe_websocket)
        for zone_id, zone in coordinator.data.items():
            entities.append(
                Control4AlarmZone(coordinator, entry_data, panel, zone_id, zone)
            )
    if entities:
        async_add_entities(entities)


class Control4AlarmZone(
    CoordinatorEntity[Control4AlarmZoneCoordinator], BinarySensorEntity
):
    """An alarm-zone state with live push events and periodic resynchronization."""

    # Some zones already have standalone sensors; users enable only the extras needed.
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: Control4AlarmZoneCoordinator,
        entry_data: dict[str, Any],
        panel: dict[str, Any],
        zone_id: int,
        zone: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._entry_data = entry_data
        self._panel = panel
        self._zone_id = zone_id
        self._attr_name = zone.get("name") or f"Zone {zone_id}"
        self._attr_unique_id = (
            f"{entry_data[CONF_CONTROLLER_UNIQUE_ID]}_panel_{panel['id']}_zone_{zone_id}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(panel["parentId"]))}
        )
        zone_type = zone.get("type")
        self._attr_extra_state_attributes = {
            "alarm_zone_id": zone_id,
            "control4_panel_id": panel["id"],
            "zone_type": zone_type,
        }
        if isinstance(zone_type, int) and zone_type in _ZONE_TYPE_DEVICE_CLASS:
            self._attr_device_class = _ZONE_TYPE_DEVICE_CLASS[zone_type]

    @property
    def is_on(self) -> bool | None:
        """Return True if the alarm zone is open/triggered."""
        return zone_open((self.coordinator.data or {}).get(self._zone_id))

    @property
    def available(self) -> bool:
        """Return True only when connected and the zone has an explicit bool state."""
        return (
            super().available
            and not self.coordinator.ws_disconnected
            and self.is_on is not None
        )
