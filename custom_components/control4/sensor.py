"""Platform for Control4 sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity
from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONF_TOKEN_EXPIRY,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
    SIGNAL_CONNECTION_STATE,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)


@dataclass
class _SensorMap:
    key: str
    name_suffix: str
    unit: str | None
    device_class: SensorDeviceClass | None
    state_class: SensorStateClass | None
    value_fn: Callable[[Any], Any] | None = None
    proxies: set[str] | None = None
    visible_default: bool = False


SENSORS: list[_SensorMap] = [
    _SensorMap(
        key="CURRENT_POWER",
        name_suffix="Power",
        unit="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        proxies={"light_v2"},
        visible_default=False,
    ),
    _SensorMap(
        key="ENERGY_USED_TODAY",
        name_suffix="Energy Today",
        unit="Wh",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        proxies={"light_v2"},
        visible_default=False,
    ),
    _SensorMap(
        key="ENERGY_USED",
        name_suffix="Energy",
        unit="Wh",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        proxies={"light_v2"},
        visible_default=False,
    ),
    _SensorMap(
        key="BATTERY_LEVEL",
        name_suffix="Battery",
        unit=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        proxies={"control4_sr260"},
        visible_default=True,
    ),
]

_SUPPORTED_SENSOR_PROXIES: set[str] = set().union(
    *(sm.proxies for sm in SENSORS if sm.proxies)
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 attribute and diagnostic sensors."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director_all_items = entry_data[CONF_DIRECTOR_ALL_ITEMS]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID) or {
        item["id"]: item for item in director_all_items if "id" in item
    }

    entities: list[SensorEntity] = [
        Control4TokenExpirySensor(entry, entry_data)
    ]

    for item in director_all_items:
        try:
            if item.get("type") != CONTROL4_ENTITY_TYPE or not item.get("id"):
                continue

            item_proxy = item.get("proxy")
            # Filter by proxy BEFORE making any Director HTTP call!
            if item_proxy not in _SUPPORTED_SENSOR_PROXIES:
                continue

            item_id = item["id"]
            item_area = item.get("roomName")
            item_parent_id = item["parentId"]

            parent_item = items_by_id.get(item_parent_id)
            if parent_item and parent_item.get("typeName") != "room":
                device_id = item_parent_id
                item_manufacturer = parent_item.get("manufacturer")
                item_device_name = parent_item.get("name")
                item_model = parent_item.get("model")
            else:
                # Standalone devices like SR-260 whose parentId is the room itself
                device_id = item_id
                item_manufacturer = item.get("manufacturer") or "Control4"
                item_device_name = item.get("name")
                item_model = item.get("model") or item_proxy

            attrs = await director_get_entry_variables(hass, entry, item_id)

            for sm in SENSORS:
                if sm.key in attrs and sm.proxies and item_proxy in sm.proxies:
                    entities.append(
                        Control4AttrSensor(
                            entry_data=entry_data,
                            entry=entry,
                            name=sm.name_suffix,
                            idx=item_id,
                            device_name=item_device_name,
                            device_manufacturer=item_manufacturer,
                            device_model=item_model,
                            device_id=device_id,
                            device_area=item_area,
                            device_attributes=attrs,
                            sensor_map=sm,
                        )
                    )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Skipping invalid sensor item: %s", item, exc_info=True)
            continue

    if entities:
        async_add_entities(entities)


class Control4AttrSensor(Control4Entity, SensorEntity):  # type: ignore[misc]
    """Sensor exposing a Control4 device attribute via WebSocket."""

    _attr_has_entity_name = True
    _attr_should_poll = False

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
        sensor_map: _SensorMap,
    ) -> None:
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
        self._sm = sensor_map
        self._attr_unique_id = f"{idx}-{sensor_map.key.lower()}"
        self._attr_native_unit_of_measurement = sensor_map.unit
        self._attr_device_class = sensor_map.device_class
        self._attr_state_class = sensor_map.state_class
        self._attr_entity_registry_visible_default = sensor_map.visible_default

    @property
    def available(self) -> bool:  # type: ignore[override]
        return super().available and (self._sm.key in self.extra_state_attributes)

    @property
    def native_value(self) -> Any:  # type: ignore[override]
        """Retrieve the numeric value from extra_state_attributes."""
        raw = self.extra_state_attributes.get(self._sm.key)
        if raw is None:
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if self._sm.value_fn:
            val = self._sm.value_fn(val)
        return val


class Control4TokenExpirySensor(SensorEntity):
    """Diagnostic timestamp sensor showing when the Director bearer token expires."""

    _attr_has_entity_name = True
    _attr_name = "Director Token Expiry"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, entry_data: dict[str, Any]) -> None:
        self._entry = entry
        self._entry_data = entry_data
        controller_uid = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._attr_unique_id = f"{controller_uid}_token_expiry"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, controller_uid)})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CONNECTION_STATE.format(entry_id=self._entry.entry_id),
                self._handle_update,
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> datetime | None:
        val = self._entry_data.get(CONF_TOKEN_EXPIRY)
        return val if isinstance(val, datetime) else None
