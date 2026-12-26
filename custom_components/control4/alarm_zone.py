"""Control4 alarm zones as optional binary sensors.

Some alarm drivers only list zones in the setup of the security panel, without an item in
the sensors category for each one.
"""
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
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    ALARM_ZONE_SCAN_INTERVAL_SEC,
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_WEBSOCKET,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

CONTROL4_PANEL_PROXY = "securitypanel"
CONTROL4_MOTION_ZONE_TYPE = 5


def parse_zones(setup: Any) -> dict[int, dict[str, Any]]:
    """Return the zones in the setup of a security panel, by zone id."""
    try:
        rows = setup["panel_setup"]["all_zones"]["zone_info"]
    except (KeyError, TypeError):
        return {}
    # A single zone is not in a list
    if isinstance(rows, dict):
        rows = [rows]

    zones = {}
    for row in rows or []:
        try:
            zones[int(row["id"])] = dict(row)
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("Skipping unknown alarm zone: %s", row)
    return zones


def parse_zone_event(message: dict[str, Any]) -> tuple[int, bool] | None:
    """Return the zone id and whether it is open, if a message has the state of a zone."""
    data = message.get("data")
    zone = data.get("zone_state") if isinstance(data, dict) else None
    if not isinstance(zone, dict) or not isinstance(zone.get("is_open"), bool):
        return None
    try:
        return int(zone["id"]), zone["is_open"]
    except (KeyError, TypeError, ValueError):
        return None


class Control4AlarmZoneCoordinator(DataUpdateCoordinator[dict[int, dict[str, Any]]]):
    """Keep the zones of one security panel, for all of its zone entities.

    Zones are updated by websocket. The panel is also read regularly while any zone is
    enabled, since a missed update would otherwise leave a zone in the wrong state.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        panel: dict[str, Any],
    ) -> None:
        """Initialize the coordinator of a security panel."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Control4 security panel {panel['id']} zones",
            update_interval=timedelta(seconds=ALARM_ZONE_SCAN_INTERVAL_SEC),
        )
        self._entry_data = entry_data
        self._panel_id = panel["id"]
        self._item_ids = {panel["id"], panel["parentId"]}
        self.connected = True

    async def _async_update_data(self) -> dict[int, dict[str, Any]]:
        """Read the zones from the security panel."""
        try:
            # Get the director each time, since it is replaced when the token is refreshed
            setup = await self._entry_data[CONF_DIRECTOR].get_item_setup(self._panel_id)
        except Exception as exception:
            # Only show the type, since the message can contain the whole response
            raise UpdateFailed(
                f"Could not read alarm zones ({type(exception).__name__})"
            ) from exception
        return parse_zones(setup)

    def subscribe(self) -> None:
        """Register for the websocket updates of the panel."""
        for item_id in self._item_ids:
            self._entry_data[CONF_WEBSOCKET].add_item_callback(
                item_id, self._update_callback
            )

    def unsubscribe(self) -> None:
        """Unregister from the websocket updates of the panel."""
        for item_id in self._item_ids:
            self._entry_data[CONF_WEBSOCKET].remove_item_callback(
                item_id, self._update_callback
            )

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update a zone after receiving a websocket update."""
        # Message will be False when a websocket disconnect is detected
        if message is False:
            self.connected = False
            self.async_update_listeners()
            return

        if not self.connected:
            # Zones can have changed while disconnected
            self.connected = True
            await self.async_request_refresh()

        if (event := parse_zone_event(message)) is None:
            return
        zone_id, is_open = event
        zones = self.data or {}
        zone = {**zones.get(zone_id, {"id": zone_id}), "open": is_open}
        # Not async_set_updated_data, which would postpone the next read of the panel
        self.data = {**zones, zone_id: zone}
        self.async_update_listeners()


async def async_setup_alarm_zones(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Set up a binary sensor for each zone of each security panel."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    panels = [
        item
        for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]
        if item.get("type") == CONTROL4_ENTITY_TYPE
        and item.get("proxy") == CONTROL4_PANEL_PROXY
    ]

    for panel in panels:
        coordinator = Control4AlarmZoneCoordinator(hass, entry, entry_data, panel)
        # Zones are optional, so the other sensors are set up even if this fails
        await coordinator.async_refresh()
        if not coordinator.last_update_success or not coordinator.data:
            continue

        coordinator.subscribe()
        entry.async_on_unload(coordinator.unsubscribe)
        async_add_entities(
            Control4AlarmZone(coordinator, entry_data, panel, zone_id)
            for zone_id in coordinator.data
        )


class Control4AlarmZone(
    CoordinatorEntity[Control4AlarmZoneCoordinator], BinarySensorEntity
):
    """Control4 alarm zone entity."""

    # Many zones already have an entity from the sensors category
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: Control4AlarmZoneCoordinator,
        entry_data: dict[str, Any],
        panel: dict[str, Any],
        zone_id: int,
    ) -> None:
        """Initialize Control4 alarm zone entity."""
        super().__init__(coordinator)
        self._zone_id = zone_id
        zone = coordinator.data[zone_id]
        self._attr_name = zone.get("name") or f"Zone {zone_id}"
        # Zones can be renamed, so the name is not part of the unique id
        self._attr_unique_id = (
            f"{entry_data[CONF_CONTROLLER_UNIQUE_ID]}_panel_{panel['id']}_zone_{zone_id}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(panel["parentId"]))}
        )
        self._attr_extra_state_attributes = {
            "alarm_zone_id": zone_id,
            "zone_type": zone.get("type"),
        }
        if zone.get("type") == CONTROL4_MOTION_ZONE_TYPE:
            self._attr_device_class = BinarySensorDeviceClass.MOTION

    @property
    def is_on(self) -> bool | None:
        """Return true if the zone is open."""
        is_open = self.coordinator.data.get(self._zone_id, {}).get("open")
        return is_open if isinstance(is_open, bool) else None

    @property
    def available(self) -> bool:
        """Return false if the state of the zone is not known, instead of showing it as closed."""
        return super().available and self.coordinator.connected and self.is_on is not None
