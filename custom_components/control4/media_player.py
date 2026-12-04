"""Platform for Control4 Rooms Media Players."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from datetime import timedelta
import enum
from functools import cached_property
import logging
from typing import Any
import xml.etree.ElementTree as ET

from pyControl4.error_handling import C4Exception
from pyControl4.room import C4Room

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
)
from homeassistant.components.media_player.const import (
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from . import Control4CoordinatorEntity
from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_MODEL,
    CONF_UI_CONFIGURATION,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .director_utils import (
    async_send_item_command,
    call_director_with_retry,
    director_get_entry_variables,
    parse_c4_bool,
    update_variables_for_config_entry,
)

_LOGGER = logging.getLogger(__name__)

CONTROL4_POWER_STATE = "POWER_STATE"
CONTROL4_VOLUME_STATE = "CURRENT_VOLUME"
CONTROL4_MUTED_STATE = "IS_MUTED"
CONTROL4_HAS_DISCRETE_VOLUME = "HAS_DISCRETE_VOLUME"
CONTROL4_HAS_DISCRETE_MUTE = "HAS_DISCRETE_MUTE"
CONTROL4_CURRENT_VIDEO_DEVICE = "CURRENT_VIDEO_DEVICE"
CONTROL4_CURRENT_AUDIO_DEVICE = "CURRENT_AUDIO_DEVICE"
CONTROL4_CURRENT_SELECTED_DEVICE = "CURRENT_SELECTED_DEVICE"
CONTROL4_CURRENT_AUDIO_PATH = "CURRENT_AUDIO_PATH"
CONTROL4_PLAYING = "PLAYING"
CONTROL4_PAUSED = "PAUSED"
CONTROL4_STOPPED = "STOPPED"
CONTROL4_MEDIA_INFO = "CURRENT MEDIA INFO"
CONTROL4_QUEUE_STATUS = "QUEUE_STATUS"
CONTROL4_QUEUE_STATUS_V2 = "QUEUE_STATUS_V2"

VARIABLES_OF_INTEREST = {
    CONTROL4_POWER_STATE,
    CONTROL4_VOLUME_STATE,
    CONTROL4_MUTED_STATE,
    CONTROL4_HAS_DISCRETE_VOLUME,
    CONTROL4_HAS_DISCRETE_MUTE,
    CONTROL4_CURRENT_VIDEO_DEVICE,
    CONTROL4_CURRENT_AUDIO_DEVICE,
    CONTROL4_CURRENT_SELECTED_DEVICE,
    CONTROL4_CURRENT_AUDIO_PATH,
    CONTROL4_MEDIA_INFO,
    CONTROL4_PLAYING,
    CONTROL4_PAUSED,
    CONTROL4_STOPPED,
    CONTROL4_QUEUE_STATUS,
    CONTROL4_QUEUE_STATUS_V2,
}

_PHYSICAL_AUDIO_OUT_CLASSES = {
    "STEREO",
    "DIGITAL_COAX",
    "DIGITAL_OPTICAL",
}

CONTROL4_MEDIA_JOIN_EVENT = "control4_media_join"
CONTROL4_MEDIA_JOIN_EVENT_ENTITIES = "joining_entities"
CONTROL4_MEDIA_JOIN_EVENT_SOURCE_IDX = "source_idx"


class _SourceType(enum.Enum):
    AUDIO = 1
    VIDEO = 2


@dataclass
class _RoomSource:
    """Class for Room Source."""

    source_type: set[_SourceType]
    idx: int
    name: str
    group_members: set[str] = field(default_factory=set)


@dataclass
class _RoomExtraStoredData(ExtraStoredData):
    """Persisted last selected source so TURN_ON can restore playback."""

    last_source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"last_source": self.last_source}

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> _RoomExtraStoredData:
        return cls(last_source=restored.get("last_source"))


def _safe_b64_decode(raw: Any) -> str | None:
    """Safely decode a Control4 base64 string field as UTF-8."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        decoded = base64.b64decode(raw, validate=False).decode(
            "utf-8", errors="replace"
        )
        return decoded or None
    except (ValueError, binascii.Error):
        return raw


def _parse_audio_path_hops(path_xml: Any) -> list[tuple[int, int]]:
    """Parse Control4 CURRENT_AUDIO_PATH XML into ``(device_id, provider_binding_id)`` hops."""
    if not path_xml or not isinstance(path_xml, str) or "<" not in path_xml:
        return []
    try:
        root = ET.fromstring(path_xml)
    except ET.ParseError:
        return []
    hops: list[tuple[int, int]] = []
    for dev in root.findall(".//device"):
        raw_id = dev.findtext("id")
        raw_prov = dev.findtext("provider_binding_id")
        try:
            if raw_id is not None and raw_prov is not None:
                hops.append((int(raw_id), int(raw_prov)))
        except ValueError:
            continue
    return hops


def _extract_queue_room_ids(queue_entry: dict[str, Any]) -> set[int]:
    """Extract room IDs attached to a Digital Media QUEUE_STATUS / QUEUE_STATUS_V2 entry."""
    room_ids: set[int] = set()
    rooms = queue_entry.get("rooms")
    raw_ids: list[Any] = []
    if isinstance(rooms, dict):
        val = rooms.get("id")
        if isinstance(val, list):
            raw_ids.extend(val)
        elif val is not None:
            raw_ids.append(val)
    elif isinstance(rooms, list):
        for item in rooms:
            if isinstance(item, dict) and item.get("id") is not None:
                raw_ids.append(item["id"])
            elif item is not None:
                raw_ids.append(item)
    if not raw_ids and queue_entry.get("owner") is not None:
        raw_ids.append(queue_entry["owner"])
    for raw in raw_ids:
        try:
            room_ids.add(int(raw))
        except (TypeError, ValueError):
            continue
    return room_ids


def _parse_queue_state_for_room(
    coordinator_data: dict[int, dict[str, Any]] | None,
    room_id: int,
    preferred_item_id: int | None = None,
) -> MediaPlayerState | None:
    """Resolve playback state for ``room_id`` from Digital Media QUEUE_STATUS_V2 / QUEUE_STATUS."""
    if not coordinator_data:
        return None
    item_ids: list[int] = []
    if preferred_item_id is not None and preferred_item_id in coordinator_data:
        item_ids.append(preferred_item_id)
    for item_id in coordinator_data:
        if item_id != preferred_item_id:
            item_ids.append(item_id)

    for var_name in (CONTROL4_QUEUE_STATUS_V2, CONTROL4_QUEUE_STATUS):
        for item_id in item_ids:
            item_vars = coordinator_data.get(item_id)
            if not isinstance(item_vars, dict):
                continue
            raw_status = item_vars.get(var_name)
            if not isinstance(raw_status, dict):
                continue
            queues_container = raw_status.get("queues")
            if not isinstance(queues_container, dict):
                continue
            raw_queues = queues_container.get("queue")
            if isinstance(raw_queues, dict):
                queue_list = [raw_queues]
            elif isinstance(raw_queues, list):
                queue_list = [q for q in raw_queues if isinstance(q, dict)]
            else:
                continue
            for queue_entry in queue_list:
                if room_id not in _extract_queue_room_ids(queue_entry):
                    continue
                state_str = str(queue_entry.get("state") or "").strip().lower()
                if state_str in ("play", "playing"):
                    return MediaPlayerState.PLAYING
                if state_str in ("pause", "paused"):
                    return MediaPlayerState.PAUSED
                if state_str in ("stop", "stopped"):
                    return MediaPlayerState.ON
    return None


async def _discover_controller_audio_outputs(
    hass: HomeAssistant,
    entry: ConfigEntry,
    entry_data: dict[str, Any],
    coordinator: DataUpdateCoordinator[dict[int, dict[str, Any]]],
    rooms_by_id: dict[int, str],
    items_by_id: dict[int, dict[str, Any]],
    item_to_parent_map: dict[int, int],
) -> list[Control4AudioOutput]:
    """Discover connected physical audio outputs on Control4 controllers (e.g. Audio Out 1/2)."""
    # Clean up any legacy per-output synthetic devices so outputs stay on the controller device.
    dev_reg = dr.async_get(hass)
    if hasattr(dr, "async_entries_for_config_entry"):
        for dev in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
            if any(
                ident[0] == DOMAIN and str(ident[1]).startswith("audio_out_")
                for ident in getattr(dev, "identifiers", ())
            ):
                dev_reg.async_remove_device(dev.id)

    controllers = [
        item
        for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]
        if item.get("type") == CONTROL4_ENTITY_TYPE
        and item.get("proxy") == "controller"
        and item.get("id") is not None
    ]
    outputs: list[Control4AudioOutput] = []
    for ctrl in controllers:
        ctrl_id = int(ctrl["id"])
        try:
            bindings = await call_director_with_retry(
                hass, entry, lambda d, i=ctrl_id: d.get_item_bindings(i)
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Unable to inspect audio output bindings for controller %s: %s",
                ctrl_id,
                err,
            )
            continue
        if not isinstance(bindings, list):
            continue
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            if binding.get("id") != ctrl_id or binding.get("hidden"):
                continue
            if (
                binding.get("bindingType") != "Audio"
                or binding.get("inputoutput") != "Output"
            ):
                continue
            if (
                str(binding.get("bindingClass", "")).upper()
                not in _PHYSICAL_AUDIO_OUT_CLASSES
            ):
                continue
            connections = binding.get("connections")
            if not isinstance(connections, list) or not connections:
                continue
            outputs.append(
                Control4AudioOutput(
                    hass,
                    entry,
                    entry_data,
                    coordinator,
                    ctrl,
                    binding,
                    rooms_by_id,
                    items_by_id,
                    item_to_parent_map,
                )
            )
    return outputs


async def get_rooms(hass: HomeAssistant, entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return a list of all Control4 rooms."""
    director_all_items = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR_ALL_ITEMS]
    return [
        item
        for item in director_all_items
        if item.get("typeName") == "room" and item.get("id") is not None
    ]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 rooms from a config entry."""
    all_rooms = await get_rooms(hass, entry)
    if not all_rooms:
        return

    entry_data = hass.data[DOMAIN][entry.entry_id]
    scan_interval = entry_data[CONF_SCAN_INTERVAL]
    _LOGGER.debug("Scan interval = %s", scan_interval)

    async def async_update_data() -> dict[int, dict[str, Any]]:
        """Fetch data from Control4 director."""
        try:
            return await update_variables_for_config_entry(
                hass, entry, VARIABLES_OF_INTEREST
            )
        except C4Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

    coordinator = DataUpdateCoordinator[dict[int, dict[str, Any]]](
        hass,
        _LOGGER,
        config_entry=entry,
        name="control4_room",
        update_method=async_update_data,
        update_interval=timedelta(seconds=scan_interval),
    )

    await coordinator.async_refresh()

    items_by_id = {
        item["id"]: item
        for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]
        if "id" in item
    }
    item_to_parent_map = {
        k: item["parentId"]
        for k, item in items_by_id.items()
        if "parentId" in item and k > 1
    }

    ui_config = entry_data.get(CONF_UI_CONFIGURATION) or {"experiences": []}
    experiences = ui_config.get("experiences") or []
    sources: dict[int, _RoomSource] = {}

    entity_list: list[MediaPlayerEntity] = []
    rooms_by_id = {int(room["id"]): str(room["name"]) for room in all_rooms if "name" in room}
    for room in all_rooms:
        room_id = room["id"]
        room_sources: dict[int, _RoomSource] = {}

        for exp in experiences:
            if room_id != exp.get("room_id"):
                continue
            exp_type = exp.get("type")
            if exp_type not in ("listen", "watch"):
                continue

            dev_type = (
                _SourceType.AUDIO if exp_type == "listen" else _SourceType.VIDEO
            )
            raw_sources = (exp.get("sources") or {}).get("source") or []
            if isinstance(raw_sources, dict):
                raw_sources = [raw_sources]

            for source in raw_sources:
                if not isinstance(source, dict) or "id" not in source:
                    continue
                try:
                    dev_id = int(source["id"])
                except (TypeError, ValueError):
                    continue
                if dev_id <= 0:
                    continue
                name = (
                    source.get("name")
                    or items_by_id.get(dev_id, {}).get("name")
                    or f"Unknown Device - {dev_id}"
                )
                if dev_id in sources:
                    sources[dev_id].source_type.add(dev_type)
                else:
                    sources[dev_id] = _RoomSource(
                        source_type={dev_type}, idx=dev_id, name=str(name)
                    )
                room_sources[dev_id] = sources[dev_id]

        if room_sources:
            item_attributes = await director_get_entry_variables(hass, entry, room_id)
            try:
                hidden = bool(room.get("roomHidden", False))
                entity_list.append(
                    Control4Room(
                        hass,
                        entry,
                        entry_data,
                        coordinator,
                        room["name"],
                        room_id,
                        item_to_parent_map,
                        room_sources,
                        hidden,
                        item_attributes,
                    )
                )
            except KeyError:
                _LOGGER.exception(
                    "Unknown device properties received from Control4: %s",
                    room,
                )
                continue

    audio_outputs = await _discover_controller_audio_outputs(
        hass,
        entry,
        entry_data,
        coordinator,
        rooms_by_id,
        items_by_id,
        item_to_parent_map,
    )
    entity_list.extend(audio_outputs)

    if entity_list:
        async_add_entities(entity_list)


class Control4Room(Control4CoordinatorEntity, RestoreEntity, MediaPlayerEntity):  # type: ignore[misc]
    """Control4 Room media player entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        entry_data: dict,
        coordinator: DataUpdateCoordinator[dict[int, dict[str, Any]]],
        name: str,
        room_id: int,
        id_to_parent: dict[int, int],
        sources: dict[int, _RoomSource],
        room_hidden: bool,
        device_attributes: dict,
    ) -> None:
        """Initialize Control4 room entity."""
        super().__init__(
            entry_data,
            coordinator,
            None,
            room_id,
            device_name=name,
            device_manufacturer="Control4",
            device_model="Room Media Player",
            device_id=room_id,
            device_area=name,
            device_attributes=device_attributes,
            entry_id=entry.entry_id,
        )
        self.hass = hass
        self._entry = entry
        self._attr_entity_registry_enabled_default = not room_hidden
        self._id_to_parent = id_to_parent
        self._sources = sources
        self._attr_supported_features = (
            MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.STOP
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET
            | MediaPlayerEntityFeature.VOLUME_STEP
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.SELECT_SOURCE
            | MediaPlayerEntityFeature.GROUPING
        )
        self._current_source: _RoomSource | None = None
        self._last_source: str | None = None

    async def async_added_to_hass(self) -> None:
        """Restore last source and subscribe to group-join events."""
        await super().async_added_to_hass()
        if last_extra := await self.async_get_last_extra_data():
            restored = _RoomExtraStoredData.from_dict(last_extra.as_dict())
            self._last_source = restored.last_source

        self.async_on_remove(
            self.hass.bus.async_listen(CONTROL4_MEDIA_JOIN_EVENT, self._handle_join)
        )
        self._sync_current_source()

    async def async_will_remove_from_hass(self) -> None:
        """Remove this room from any active source group on removal."""
        if self._current_source is not None and self.entity_id:
            self._current_source.group_members.discard(self.entity_id)
        await super().async_will_remove_from_hass()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        """Persist last selected source across HA restarts."""
        return _RoomExtraStoredData(last_source=self._last_source)

    async def _handle_join(self, event: Any) -> None:
        joining_entities = event.data.get(CONTROL4_MEDIA_JOIN_EVENT_ENTITIES) or ()
        if self.entity_id in joining_entities:
            source_idx = event.data.get(CONTROL4_MEDIA_JOIN_EVENT_SOURCE_IDX)
            if source_idx in self._sources:
                await self.async_select_source(self._sources[source_idx].name)

    def _sync_current_source(self) -> None:
        updated_source_idx = self._get_current_playing_device_id()
        if (
            self._current_source is not None
            and self._current_source.idx != updated_source_idx
            and self.entity_id
        ):
            self._current_source.group_members.discard(self.entity_id)

        if updated_source_idx in self._sources:
            self._current_source = self._sources[updated_source_idx]
            self._last_source = self._current_source.name
            if self.entity_id:
                self._current_source.group_members.add(self.entity_id)
        else:
            self._current_source = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._sync_current_source()
        self.async_write_ha_state()

    def _create_api_object(self) -> C4Room:
        """Create a pyControl4 C4Room using the latest refreshed director."""
        return C4Room(self.entry_data[CONF_DIRECTOR], self._idx)

    @property
    def available(self) -> bool:  # type: ignore[override]
        """Return True if coordinator succeeded and has data for this room."""
        return super().available and bool(
            self.coordinator.data and self._idx in self.coordinator.data
        )

    def _room_data(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self._idx, {})

    def _get_device_from_variable(self, var: str) -> int | None:
        current_device = self._room_data().get(var)
        try:
            dev_id = int(current_device)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return dev_id if dev_id > 0 else None

    def _get_current_video_device_id(self) -> int | None:
        return self._get_device_from_variable(CONTROL4_CURRENT_VIDEO_DEVICE)

    def _get_media_info(self) -> dict[str, Any] | None:
        """Get the Media Info Dictionary if populated (guards OS 2.x empty strings)."""
        media_info = self._room_data().get(CONTROL4_MEDIA_INFO)
        if not isinstance(media_info, dict):
            return None
        inner = media_info.get("mediainfo")
        if isinstance(inner, dict) and inner:
            return inner
        return None

    def _get_current_playing_device_id(self) -> int | None:
        media_info = self._get_media_info()
        if media_info:
            for key in ("medSrcDev", "deviceid"):
                raw = media_info.get(key)
                try:
                    dev_id = int(raw)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    continue
                if dev_id > 0 and (dev_id in self._sources or key == "deviceid"):
                    return dev_id
        for var in (
            CONTROL4_CURRENT_SELECTED_DEVICE,
            CONTROL4_CURRENT_VIDEO_DEVICE,
            CONTROL4_CURRENT_AUDIO_DEVICE,
        ):
            dev_id = self._get_device_from_variable(var)
            if dev_id:
                return dev_id
        return None

    def _get_current_source_state(self) -> MediaPlayerState | None:
        current_source = self._get_current_playing_device_id()
        visited: set[int] = set()
        while current_source and current_source not in visited:
            visited.add(current_source)
            current_data = (self.coordinator.data or {}).get(current_source)
            if isinstance(current_data, dict):
                if parse_c4_bool(current_data.get(CONTROL4_PLAYING)):
                    return MediaPlayerState.PLAYING
                if parse_c4_bool(current_data.get(CONTROL4_PAUSED)):
                    return MediaPlayerState.PAUSED
                if parse_c4_bool(current_data.get(CONTROL4_STOPPED)):
                    return MediaPlayerState.ON
            current_source = self._id_to_parent.get(current_source)
        # Digital Media sources (TuneIn, Spotify, AirPlay, My Music) track playback
        # in QUEUE_STATUS_V2 / QUEUE_STATUS rather than PLAYING/PAUSED/STOPPED variables.
        media_dev = self._get_device_from_variable(CONTROL4_CURRENT_AUDIO_DEVICE)
        return _parse_queue_state_for_room(self.coordinator.data, self._idx, media_dev)

    @cached_property
    def device_class(self) -> MediaPlayerDeviceClass | None:
        """Return TV if room has video sources, else SPEAKER."""
        for avail_source in self._sources.values():
            if _SourceType.VIDEO in avail_source.source_type:
                return MediaPlayerDeviceClass.TV
        return MediaPlayerDeviceClass.SPEAKER

    @property
    def state(self) -> MediaPlayerState | None:  # type: ignore[override]
        """Return whether this room is playing, paused, on, or off/idle."""
        if not self.available:
            return None
        if not parse_c4_bool(self._room_data().get(CONTROL4_POWER_STATE)):
            return MediaPlayerState.OFF
        if source_state := self._get_current_source_state():
            return source_state
        media_info = self._get_media_info()
        if media_info and media_info.get("title"):
            return MediaPlayerState.PLAYING
        return MediaPlayerState.ON

    @property
    def source(self) -> str | None:  # type: ignore[override]
        """Get the current source."""
        current_source = self._get_current_playing_device_id()
        if not current_source or current_source not in self._sources:
            return None
        return self._sources[current_source].name

    @property
    def media_title(self) -> str | None:  # type: ignore[override]
        """Get the Media Title."""
        media_info = self._get_media_info()
        if media_info and media_info.get("title"):
            return str(media_info["title"])
        current_source = self._get_current_playing_device_id()
        if not current_source or current_source not in self._sources:
            return None
        return self._sources[current_source].name

    @property
    def media_playlist(self) -> str | None:  # type: ignore[override]
        media_info = self._get_media_info()
        if not media_info or not media_info.get("genre"):
            return None
        return _safe_b64_decode(media_info["genre"])

    @property
    def media_image_url(self) -> str | None:  # type: ignore[override]
        media_info = self._get_media_info()
        if not media_info or not media_info.get("img"):
            return None
        url = _safe_b64_decode(media_info["img"])
        if not url:
            return None
        base_url_http = self.entry_data[CONF_DIRECTOR].base_url.replace(
            "https://", "http://"
        )
        return url.replace("controller:/", base_url_http)

    @property
    def media_artist(self) -> str | None:  # type: ignore[override]
        media_info = self._get_media_info()
        if not media_info or not media_info.get("artist"):
            return None
        return str(media_info["artist"])

    @property
    def media_album_name(self) -> str | None:  # type: ignore[override]
        media_info = self._get_media_info()
        if not media_info or not media_info.get("album"):
            return None
        return str(media_info["album"])

    @property
    def media_channel(self) -> str | None:  # type: ignore[override]
        media_info = self._get_media_info()
        if not media_info or not media_info.get("channel"):
            return None
        return str(media_info["channel"])

    @property
    def media_content_type(self) -> str | None:  # type: ignore[override]
        """Get current content type if available."""
        current_source = self._get_current_playing_device_id()
        if not current_source:
            return None
        if current_source == self._get_current_video_device_id():
            return MediaType.VIDEO
        return MediaType.MUSIC

    async def async_media_play_pause(self) -> None:
        """Toggle play/pause cleanly."""
        if self.state == MediaPlayerState.PLAYING:
            await self.async_media_pause()
        else:
            await self.async_media_play()

    @property
    def source_list(self) -> list[str]:  # type: ignore[override]
        """Get the available sources."""
        return [x.name for x in self._sources.values()]

    @property
    def volume_level(self) -> float | None:  # type: ignore[override]
        """Get the volume level (0.0-1.0), or None when unavailable/non-discrete."""
        data = self._room_data()
        has_discrete = data.get(CONTROL4_HAS_DISCRETE_VOLUME)
        if has_discrete is not None and not parse_c4_bool(has_discrete):
            return None
        raw_vol = data.get(CONTROL4_VOLUME_STATE)
        if raw_vol is None:
            return None
        try:
            vol = float(raw_vol)
        except (TypeError, ValueError):
            return None
        if vol < 0:
            return None
        return min(1.0, vol / 100.0)

    @property
    def is_volume_muted(self) -> bool | None:  # type: ignore[override]
        """Check if the volume is muted."""
        data = self._room_data()
        has_discrete = data.get(CONTROL4_HAS_DISCRETE_MUTE)
        if has_discrete is not None and not parse_c4_bool(has_discrete):
            return None
        return parse_c4_bool(data.get(CONTROL4_MUTED_STATE))

    @property
    def group_members(self) -> list[str] | None:  # type: ignore[override]
        current_source = self._get_current_playing_device_id()
        if not current_source or current_source not in self._sources:
            return None
        return sorted(self._sources[current_source].group_members)

    async def _send_room_command(
        self, command: str, params: dict[str, Any] | None = None
    ) -> None:
        """Send a synchronous Director command to this room with BadToken retry."""
        await async_send_item_command(
            self.hass,
            self._entry,
            self._idx,
            command,
            params,
            is_async=False,
        )

    async def async_select_source(self, source: str) -> None:
        """Select a new source."""
        current_source = self._get_current_playing_device_id()
        if current_source in self._sources and self.entity_id:
            self._sources[current_source].group_members.discard(self.entity_id)
        for avail_source in self._sources.values():
            if avail_source.name == source:
                audio_only = _SourceType.VIDEO not in avail_source.source_type
                await self._send_room_command(
                    "SELECT_AUDIO_DEVICE" if audio_only else "SELECT_VIDEO_DEVICE",
                    {"deviceid": avail_source.idx},
                )
                self._last_source = avail_source.name
                if self.entity_id:
                    avail_source.group_members.add(self.entity_id)
                break

        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        """Turn on the room by selecting the last used (or first playable) source."""
        target = self._last_source
        if not target or target not in self.source_list:
            sources = self.source_list
            if not sources:
                return
            # Avoid selecting the virtual Digital Media container when a concrete source exists.
            concrete = [
                src.name
                for src in self._sources.values()
                if src.idx != 100002 and src.name.lower() != "digital media"
            ]
            target = concrete[0] if concrete else sources[0]
        await self.async_select_source(target)

    async def async_join_players(self, group_members: list[str]) -> None:
        current_source = self._get_current_playing_device_id()
        if current_source and current_source in self._sources:
            event_data = {
                CONTROL4_MEDIA_JOIN_EVENT_SOURCE_IDX: self._sources[
                    current_source
                ].idx,
                CONTROL4_MEDIA_JOIN_EVENT_ENTITIES: group_members,
            }
            self.hass.bus.async_fire(CONTROL4_MEDIA_JOIN_EVENT, event_data)

    async def async_unjoin_player(self) -> None:
        await self.async_turn_off()

    async def async_turn_off(self) -> None:
        """Turn off the room."""
        await self._send_room_command("ROOM_OFF")
        await self.coordinator.async_request_refresh()

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute the room."""
        await self._send_room_command("MUTE_ON" if mute else "MUTE_OFF")
        await self.coordinator.async_request_refresh()

    async def async_set_volume_level(self, volume: float) -> None:
        """Set room volume, 0-1 scale."""
        level = max(0, min(100, int(round(volume * 100))))
        await self._send_room_command("SET_VOLUME_LEVEL", {"LEVEL": level})
        await self.coordinator.async_request_refresh()

    async def async_volume_up(self) -> None:
        """Increase the volume by 1."""
        await self._send_room_command("PULSE_VOL_UP")
        await self.coordinator.async_request_refresh()

    async def async_volume_down(self) -> None:
        """Decrease the volume by 1."""
        await self._send_room_command("PULSE_VOL_DOWN")
        await self.coordinator.async_request_refresh()

    async def async_media_pause(self) -> None:
        """Issue a pause command."""
        await self._send_room_command("PAUSE")
        await self.coordinator.async_request_refresh()

    async def async_media_play(self) -> None:
        """Issue a play command."""
        await self._send_room_command("PLAY")
        await self.coordinator.async_request_refresh()

    async def async_media_stop(self) -> None:
        """Issue a stop command."""
        await self._send_room_command("STOP")
        await self.coordinator.async_request_refresh()


class Control4AudioOutput(
    CoordinatorEntity[DataUpdateCoordinator[dict[int, dict[str, Any]]]],
    MediaPlayerEntity,
):
    """Line-level physical audio output on a Control4 controller (e.g. Audio Out 1/2).

    Attached directly to the Control4 controller device (no separate synthetic
    devices) as pure line-level player entities (no speaker device class and no
    volume/amplifier features).
    """

    _attr_has_entity_name = True
    _attr_device_class = None
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        coordinator: DataUpdateCoordinator[dict[int, dict[str, Any]]],
        controller_item: dict[str, Any],
        binding: dict[str, Any],
        rooms_by_id: dict[int, str],
        items_by_id: dict[int, dict[str, Any]],
        id_to_parent: dict[int, int],
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._entry = entry
        self._entry_data = entry_data
        self._controller_id = int(controller_item["id"])
        self._controller_name = str(controller_item.get("name") or "Control4")
        self._controller_room = controller_item.get("roomName")
        self._binding_id = int(binding["bindingId"])
        self._binding_name = str(
            binding.get("bindingName") or f"Audio Out {self._binding_id}"
        )
        self._binding_class = str(binding.get("bindingClass") or "")
        self._connections = list(binding.get("connections") or [])
        self._rooms_by_id = rooms_by_id
        self._items_by_id = items_by_id
        self._id_to_parent = id_to_parent
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._director_model = entry_data.get(CONF_DIRECTOR_MODEL, "Controller")
        pretty_binding = (
            self._binding_name.title()
            if self._binding_name.isupper()
            else self._binding_name
        )
        self._attr_name = pretty_binding
        self._attr_unique_id = (
            f"{self._controller_unique_id}_audio_out_"
            f"{self._controller_id}_{self._binding_id}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._controller_unique_id)}
        )

    def _active_routed_room_ids(self) -> list[int]:
        """Return active room IDs whose CURRENT_AUDIO_PATH routes through this output."""
        data = self.coordinator.data or {}
        target = (self._controller_id, self._binding_id)
        matched: list[int] = []
        for room_id in self._rooms_by_id:
            room_vars = data.get(room_id)
            if not isinstance(room_vars, dict):
                continue
            if not parse_c4_bool(room_vars.get(CONTROL4_POWER_STATE)):
                continue
            hops = _parse_audio_path_hops(room_vars.get(CONTROL4_CURRENT_AUDIO_PATH))
            if target in hops:
                matched.append(room_id)
        return matched

    def _primary_room_data(self) -> tuple[int, dict[str, Any]] | None:
        data = self.coordinator.data or {}
        for room_id in self._active_routed_room_ids():
            rv = data.get(room_id)
            if isinstance(rv, dict):
                return (room_id, rv)
        return None

    def _media_info(self) -> dict[str, Any] | None:
        primary = self._primary_room_data()
        if not primary:
            return None
        raw = primary[1].get(CONTROL4_MEDIA_INFO)
        if isinstance(raw, dict):
            inner = raw.get("mediainfo")
            if isinstance(inner, dict) and inner:
                return inner
        return None

    def _source_device_id(self) -> int | None:
        info = self._media_info()
        if info:
            for key in ("medSrcDev", "deviceid"):
                try:
                    dev_id = int(info[key])
                except (KeyError, TypeError, ValueError):
                    continue
                if dev_id > 0:
                    return dev_id
        primary = self._primary_room_data()
        if primary:
            try:
                dev_id = int(primary[1].get(CONTROL4_CURRENT_AUDIO_DEVICE) or 0)
                if dev_id > 0:
                    return dev_id
            except (TypeError, ValueError):
                pass
        return None

    def _source_playback_state(self) -> MediaPlayerState | None:
        dev_id = self._source_device_id()
        data = self.coordinator.data or {}
        visited: set[int] = set()
        while dev_id and dev_id not in visited:
            visited.add(dev_id)
            cur = data.get(dev_id)
            if isinstance(cur, dict):
                if parse_c4_bool(cur.get(CONTROL4_PLAYING)):
                    return MediaPlayerState.PLAYING
                if parse_c4_bool(cur.get(CONTROL4_PAUSED)):
                    return MediaPlayerState.PAUSED
                if parse_c4_bool(cur.get(CONTROL4_STOPPED)):
                    return MediaPlayerState.ON
            dev_id = self._id_to_parent.get(dev_id)
        primary = self._primary_room_data()
        if primary:
            room_id, room_vars = primary
            try:
                audio_dev = int(room_vars.get(CONTROL4_CURRENT_AUDIO_DEVICE) or 0) or None
            except (TypeError, ValueError):
                audio_dev = None
            return _parse_queue_state_for_room(data, room_id, audio_dev)
        return None

    @property
    def state(self) -> MediaPlayerState:  # type: ignore[override]
        """Report OFF when no room uses this output, else PLAYING/PAUSED/ON."""
        if not self._active_routed_room_ids():
            return MediaPlayerState.OFF
        if src_state := self._source_playback_state():
            return src_state
        info = self._media_info()
        if info and info.get("title"):
            return MediaPlayerState.PLAYING
        return MediaPlayerState.ON

    @property
    def media_content_type(self) -> str | None:  # type: ignore[override]
        return MediaType.MUSIC if self._active_routed_room_ids() else None

    @property
    def app_name(self) -> str | None:  # type: ignore[override]
        dev_id = self._source_device_id()
        if dev_id and dev_id in self._items_by_id:
            return str(self._items_by_id[dev_id].get("name") or "") or None
        return None

    @property
    def media_title(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        if info and info.get("title"):
            return str(info["title"])
        return self.app_name

    @property
    def media_artist(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        return str(info["artist"]) if info and info.get("artist") else None

    @property
    def media_album_name(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        return str(info["album"]) if info and info.get("album") else None

    @property
    def media_channel(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        return str(info["channel"]) if info and info.get("channel") else None

    @property
    def media_playlist(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        return _safe_b64_decode(info.get("genre")) if info else None

    @property
    def media_image_url(self) -> str | None:  # type: ignore[override]
        info = self._media_info()
        if not info or not info.get("img"):
            return None
        url = _safe_b64_decode(info["img"])
        if not url:
            return None
        base_url_http = self._entry_data[CONF_DIRECTOR].base_url.replace(
            "https://", "http://"
        )
        return url.replace("controller:/", base_url_http)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose physical cabling metadata and currently routed Control4 rooms."""
        primary_conn = self._connections[0] if self._connections else {}
        routed_ids = self._active_routed_room_ids()
        return {
            "controller_item_id": self._controller_id,
            "binding_id": self._binding_id,
            "binding_name": self._binding_name,
            "binding_class": self._binding_class,
            "connected_to_device": primary_conn.get("name"),
            "connected_to_input": primary_conn.get("bindingName"),
            "routed_rooms": [
                self._rooms_by_id[rid]
                for rid in routed_ids
                if rid in self._rooms_by_id
            ],
        }

    async def _send_to_active_rooms(self, action: str) -> None:
        for room_id in self._active_routed_room_ids():
            if action == "play":
                await async_send_item_command(
                    self._hass, self._entry, room_id, "PLAY", {}, is_async=False
                )
            elif action == "pause":
                await async_send_item_command(
                    self._hass, self._entry, room_id, "PAUSE", {}, is_async=False
                )
            elif action == "stop":
                await async_send_item_command(
                    self._hass, self._entry, room_id, "STOP", {}, is_async=False
                )
                await async_send_item_command(
                    self._hass, self._entry, room_id, "ROOM_OFF", {}, is_async=False
                )
        await self.coordinator.async_request_refresh()

    async def async_media_play(self) -> None:
        await self._send_to_active_rooms("play")

    async def async_media_pause(self) -> None:
        await self._send_to_active_rooms("pause")

    async def async_media_stop(self) -> None:
        await self._send_to_active_rooms("stop")

    async def async_turn_off(self) -> None:
        await self._send_to_active_rooms("stop")

    async def async_media_play_pause(self) -> None:
        if self.state == MediaPlayerState.PLAYING:
            await self.async_media_pause()
        else:
            await self.async_media_play()
