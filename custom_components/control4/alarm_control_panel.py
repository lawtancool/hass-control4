"""Platform for Control4 Alarm Control Panel."""

from __future__ import annotations

from functools import cached_property
import logging
from typing import Any

from pyControl4.alarm import C4SecurityPanel
import voluptuous

from homeassistant.components.alarm_control_panel import AlarmControlPanelEntity
from homeassistant.components.alarm_control_panel.const import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Control4Entity, get_items_of_category
from .const import (
    CONF_ALARM_ARM_STATES,
    CONF_ALARM_AWAY_MODE,
    CONF_ALARM_CUSTOM_BYPASS_MODE,
    CONF_ALARM_HOME_MODE,
    CONF_ALARM_NIGHT_MODE,
    CONF_ALARM_VACATION_MODE,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONTROL4_ENTITY_TYPE,
    DEFAULT_ALARM_AWAY_MODE,
    DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
    DEFAULT_ALARM_HOME_MODE,
    DEFAULT_ALARM_NIGHT_MODE,
    DEFAULT_ALARM_VACATION_MODE,
    DOMAIN,
)
from .director_utils import director_get_entry_variables, parse_c4_bool

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "security"

CONTROL4_ARMED_AWAY_VAR = "AWAY_STATE"
CONTROL4_ARMED_HOME_VAR = "HOME_STATE"
CONTROL4_DISARMED_VAR = "DISARMED_STATE"
CONTROL4_ALARM_STATE_VAR = "ALARM_STATE"
CONTROL4_DISPLAY_TEXT_VAR = "DISPLAY_TEXT"
CONTROL4_TROUBLE_TEXT_VAR = "TROUBLE_TEXT"
CONTROL4_PARTITION_STATE_VAR = "PARTITION_STATE"
CONTROL4_DELAY_TIME_REMAINING_VAR = "DELAY_TIME_REMAINING"
CONTROL4_OPEN_ZONE_COUNT_VAR = "OPEN_ZONE_COUNT"
CONTROL4_ALARM_TYPE_VAR = "ALARM_TYPE"
CONTROL4_ARMED_TYPE_VAR = "ARMED_TYPE"
CONTROL4_LAST_EMERGENCY_VAR = "LAST_EMERGENCY"
CONTROL4_LAST_ARM_FAILURE_VAR = "LAST_ARM_FAILED"

CONTROL4_EXIT_DELAY_STATE = "EXIT_DELAY"
CONTROL4_ENTRY_DELAY_STATE = "ENTRY_DELAY"
CONTROL4_ARMED_STATE = "ARMED"
CONTROL4_DISARMED_NOT_READY_STATE = "DISARMED_NOT_READY"
CONTROL4_DISARMED_READY_STATE = "DISARMED_READY"

CONTROL4_PARTITION_STATE_DATA_MAPPING = {
    "state": "PARTITION_STATE",
    "trouble": "TROUBLE_TEXT",
    "text": "DISPLAY_TEXT",
}

_ARM_MODE_AUTO_HINTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (CONF_ALARM_AWAY_MODE, DEFAULT_ALARM_AWAY_MODE, ("full arm", "away", "armed away")),
    (
        CONF_ALARM_HOME_MODE,
        DEFAULT_ALARM_HOME_MODE,
        ("part arm 1", "home", "stay", "part arm"),
    ),
    (CONF_ALARM_NIGHT_MODE, DEFAULT_ALARM_NIGHT_MODE, ("part arm 2", "night", "sleep")),
    (
        CONF_ALARM_VACATION_MODE,
        DEFAULT_ALARM_VACATION_MODE,
        ("part arm 3", "vacation", "holiday"),
    ),
    (
        CONF_ALARM_CUSTOM_BYPASS_MODE,
        DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
        ("custom", "bypass", "instant"),
    ),
)


def _auto_seed_alarm_modes(
    entry: ConfigEntry, entry_data: dict[str, Any], discovered_states: list[str]
) -> None:
    """Auto-map discovered panel arm states when the user hasn't set explicit options."""
    if not discovered_states:
        return
    used: set[str] = set()
    for conf_key, default_val, keywords in _ARM_MODE_AUTO_HINTS:
        # Respect explicit user options (including intentionally selecting "(not set)")
        if conf_key in entry.options:
            if entry.options[conf_key] != default_val:
                used.add(entry.options[conf_key])
            continue
        if entry_data.get(conf_key, default_val) != default_val:
            used.add(entry_data[conf_key])
            continue
        for kw in keywords:
            match = next(
                (
                    state
                    for state in discovered_states
                    if state not in used and kw in state.lower()
                ),
                None,
            )
            if match is not None:
                entry_data[conf_key] = match
                used.add(match)
                break


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 alarm control panel from a config entry."""
    platform = entity_platform.current_platform.get()
    if platform is not None:
        platform.async_register_entity_service(
            "send_alarm_keystrokes",
            {voluptuous.Required("keystrokes"): cv.string},
            "send_alarm_keystrokes",
        )

    entry_data = hass.data[DOMAIN][entry.entry_id]
    items_by_id = entry_data.get(CONF_DIRECTOR_ALL_ITEMS_BY_ID, {})
    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)

    entity_list: list[Control4AlarmControlPanel] = []
    director = entry_data[CONF_DIRECTOR]
    discovered_arm_states: list[str] = []

    for item in items_of_category:
        try:
            if item["type"] != CONTROL4_ENTITY_TYPE or not item.get("id"):
                continue

            capabilities = item.get("capabilities") or {}
            arm_states_raw = (
                capabilities.get("arm_states") or capabilities.get("arm_types") or ""
            )
            if isinstance(arm_states_raw, str) and arm_states_raw.strip():
                states = [s.strip() for s in arm_states_raw.split(",") if s.strip()]
                entry_data[CONF_ALARM_ARM_STATES].update(states)
                for s in states:
                    if s not in discovered_arm_states:
                        discovered_arm_states.append(s)

            item_name = str(item["name"])
            item_id = item["id"]
            item_area = item.get("roomName")
            item_parent_id = item["parentId"]
            item_proxy = item.get("proxy", "")

            parent_item = items_by_id.get(item_parent_id)
            if parent_item is None:
                parent_item = next(
                    (p for p in items_of_category if p.get("id") == item_parent_id),
                    None,
                )
            item_manufacturer = (
                parent_item.get("manufacturer") if parent_item else None
            )
            item_device_name = parent_item.get("name") if parent_item else None
            item_model = parent_item.get("model") if parent_item else None

            try:
                item_setup_info = await director.get_item_setup(item_id)
                item_enabled = (
                    item_setup_info.get("setup", {}).get("enabled", True)
                    if isinstance(item_setup_info, dict)
                    else True
                )
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "No setup info available for device %s, defaulting to enabled",
                    item_name,
                )
                item_enabled = True
        except KeyError as exception:
            _LOGGER.debug(
                "Unknown device properties received from Control4: %s %s",
                exception,
                item,
            )
            continue

        item_attributes = await director_get_entry_variables(hass, entry, item_id)

        # Parent panel wrapper proxy (e.g. Texecom item 304) has no PARTITION_STATE;
        # disable it by default on fresh installs so only real partitions are enabled.
        if (
            item_proxy == "securitypanel"
            and CONTROL4_PARTITION_STATE_VAR not in item_attributes
        ):
            item_enabled = False

        c4_alarm = C4SecurityPanel(director, item_id)
        try:
            item_emergency_types = await c4_alarm.get_emergency_types()
        except Exception:  # noqa: BLE001
            item_emergency_types = []

        entity_list.append(
            Control4AlarmControlPanel(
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
                bool(item_enabled),
                item_emergency_types,
            )
        )

    _auto_seed_alarm_modes(entry, entry_data, discovered_arm_states)

    if entity_list:
        async_add_entities(entity_list)


class Control4AlarmControlPanel(Control4Entity, AlarmControlPanelEntity):  # type: ignore[misc]
    """Control4 alarm control panel entity."""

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
        is_enabled: bool,
        emergency_types: list[str],
    ) -> None:
        """Initialize Control4 alarm control panel entity."""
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
        self._is_enabled = is_enabled
        self._emergency_types = emergency_types
        self._extra_state_attributes["zone_state"] = {}

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update state attributes after receiving a WebSocket update."""
        _LOGGER.debug(message)
        if message is False:
            self._attr_available = False
        elif isinstance(message, dict) and message.get("evtName") == "OnDataToUI":
            self._attr_available = True
            data = message.get("data")
            if isinstance(data, dict):
                if "partition_state" in data and isinstance(
                    data["partition_state"], dict
                ):
                    for key, value in data["partition_state"].items():
                        if key in CONTROL4_PARTITION_STATE_DATA_MAPPING:
                            self._extra_state_attributes[
                                CONTROL4_PARTITION_STATE_DATA_MAPPING[key]
                            ] = value
                        else:
                            self._extra_state_attributes[key.upper()] = value
                elif "text" in data:
                    self._extra_state_attributes[
                        CONTROL4_PARTITION_STATE_DATA_MAPPING["text"]
                    ] = data["text"]
                elif "zone_state" in data and isinstance(data["zone_state"], dict):
                    zdata = data["zone_state"]
                    if "id" in zdata:
                        self._extra_state_attributes["zone_state"][zdata["id"]] = zdata
                elif "devicecommand" in data and isinstance(
                    data["devicecommand"], dict
                ):
                    await self._data_to_extra_state_attributes(
                        data["devicecommand"].get("params")
                    )
                else:
                    await self._data_to_extra_state_attributes(data)
        _LOGGER.debug("Message for device %s", device)
        self.async_write_ha_state()

    def create_api_object(self) -> C4SecurityPanel:
        """Create a pyControl4 C4SecurityPanel using the latest refreshed director."""
        return C4SecurityPanel(self.entry_data[CONF_DIRECTOR], self._idx)

    @cached_property
    def entity_registry_enabled_default(self) -> bool:
        """Return if the entity should be enabled when first added."""
        return self._is_enabled

    @cached_property
    def code_format(self) -> CodeFormat:
        """Return numeric code format."""
        return CodeFormat.NUMBER

    @property
    def supported_features(self) -> AlarmControlPanelEntityFeature:  # type: ignore[override]
        """Flag supported features based on configured/auto-seeded arm modes."""
        flags = AlarmControlPanelEntityFeature(0)
        if self.entry_data.get(CONF_ALARM_AWAY_MODE) != DEFAULT_ALARM_AWAY_MODE:
            flags |= AlarmControlPanelEntityFeature.ARM_AWAY
        if self.entry_data.get(CONF_ALARM_HOME_MODE) != DEFAULT_ALARM_HOME_MODE:
            flags |= AlarmControlPanelEntityFeature.ARM_HOME
        if self.entry_data.get(CONF_ALARM_NIGHT_MODE) != DEFAULT_ALARM_NIGHT_MODE:
            flags |= AlarmControlPanelEntityFeature.ARM_NIGHT
        if (
            self.entry_data.get(CONF_ALARM_CUSTOM_BYPASS_MODE)
            != DEFAULT_ALARM_CUSTOM_BYPASS_MODE
        ):
            flags |= AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
        if (
            self.entry_data.get(CONF_ALARM_VACATION_MODE)
            != DEFAULT_ALARM_VACATION_MODE
        ):
            flags |= AlarmControlPanelEntityFeature.ARM_VACATION
        if self._emergency_types:
            flags |= AlarmControlPanelEntityFeature.TRIGGER
        return flags

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:  # type: ignore[override]
        """Return the state of the alarm panel (TRIGGERED takes top priority)."""
        if parse_c4_bool(self.extra_state_attributes.get(CONTROL4_ALARM_STATE_VAR)):
            return AlarmControlPanelState.TRIGGERED
        alarm_type = self.extra_state_attributes.get(CONTROL4_ALARM_TYPE_VAR)
        if isinstance(alarm_type, str) and alarm_type.strip():
            return AlarmControlPanelState.TRIGGERED

        partition_state = self.extra_state_attributes.get(CONTROL4_PARTITION_STATE_VAR)
        if partition_state == CONTROL4_EXIT_DELAY_STATE:
            return AlarmControlPanelState.ARMING
        if partition_state == CONTROL4_ENTRY_DELAY_STATE:
            return AlarmControlPanelState.PENDING
        if partition_state in (
            CONTROL4_DISARMED_NOT_READY_STATE,
            CONTROL4_DISARMED_READY_STATE,
        ):
            return AlarmControlPanelState.DISARMED
        if partition_state == CONTROL4_ARMED_STATE:
            armed_type = self.extra_state_attributes.get(CONTROL4_ARMED_TYPE_VAR)
            if armed_type == self.entry_data.get(CONF_ALARM_AWAY_MODE):
                return AlarmControlPanelState.ARMED_AWAY
            if armed_type == self.entry_data.get(CONF_ALARM_HOME_MODE):
                return AlarmControlPanelState.ARMED_HOME
            if armed_type == self.entry_data.get(CONF_ALARM_NIGHT_MODE):
                return AlarmControlPanelState.ARMED_NIGHT
            if armed_type == self.entry_data.get(CONF_ALARM_CUSTOM_BYPASS_MODE):
                return AlarmControlPanelState.ARMED_CUSTOM_BYPASS
            if armed_type == self.entry_data.get(CONF_ALARM_VACATION_MODE):
                return AlarmControlPanelState.ARMED_VACATION
            # Armed in an unmapped mode — still report ARMED_AWAY rather than unknown
            return AlarmControlPanelState.ARMED_AWAY

        return None

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send arm away command."""
        await self.create_api_object().set_arm(
            code or "", self.entry_data[CONF_ALARM_AWAY_MODE]
        )

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Send arm home command."""
        await self.create_api_object().set_arm(
            code or "", self.entry_data[CONF_ALARM_HOME_MODE]
        )

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Send arm night command."""
        await self.create_api_object().set_arm(
            code or "", self.entry_data[CONF_ALARM_NIGHT_MODE]
        )

    async def async_alarm_arm_custom_bypass(self, code: str | None = None) -> None:
        """Send arm custom bypass command."""
        await self.create_api_object().set_arm(
            code or "", self.entry_data[CONF_ALARM_CUSTOM_BYPASS_MODE]
        )

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        """Send arm vacation command."""
        await self.create_api_object().set_arm(
            code or "", self.entry_data[CONF_ALARM_VACATION_MODE]
        )

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Send disarm command."""
        await self.create_api_object().set_disarm(code or "")

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Send trigger/emergency command."""
        if not self._emergency_types:
            return
        c4_alarm = self.create_api_object()
        preferred_order = ["Police", "Fire", "Medical", "Panic"]
        emergency_type = next(
            (t for t in preferred_order if t in self._emergency_types),
            self._emergency_types[0],
        )
        await c4_alarm.trigger_emergency(emergency_type)

    async def send_alarm_keystrokes(self, keystrokes: str) -> None:
        """Send custom keystrokes."""
        c4_alarm = self.create_api_object()
        for key in keystrokes:
            await c4_alarm.send_key_press(key)
