"""Provides data updates and resilient Director helpers for Control4 platforms."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Set
import json
import logging
from typing import Any
from xml.parsers.expat import ExpatError

from pyControl4.director import C4Director
from pyControl4.error_handling import BadToken, C4Exception, NotFound, Unauthorized

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_DIRECTOR, DOMAIN

_LOGGER = logging.getLogger(__name__)

_ROOM_MEDIA_CONCURRENCY = 6


def parse_c4_bool(value: Any) -> bool | None:
    """Safely parse Control4 boolean values (bool, int, '0'/'1', 'true'/'false')."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "undefined":
            return None
        if normalized in ("1", "true", "yes", "on"):
            return True
        if normalized in ("0", "false", "no", "off", ""):
            return False
        try:
            return float(normalized) != 0
        except ValueError:
            return bool(normalized)
    return bool(value)


async def call_director_with_retry[T](
    hass: HomeAssistant,
    entry: ConfigEntry,
    coro_factory: Callable[[C4Director], Awaitable[T]],
) -> T:
    """Execute a Director call and refresh tokens once if the bearer token expired."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director: C4Director = entry_data[CONF_DIRECTOR]
    try:
        return await coro_factory(director)
    except (BadToken, Unauthorized):
        _LOGGER.info(
            "Control4 Director token rejected for %s; refreshing token and retrying once",
            entry.entry_id,
        )
        # Local import avoids circular dependency with __init__.py
        from . import refresh_tokens  # noqa: PLC0415

        await refresh_tokens(hass, entry)
        refreshed_director: C4Director = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR]
        return await coro_factory(refreshed_director)


async def director_get_entry_variables(
    hass: HomeAssistant, entry: ConfigEntry, item_id: int
) -> dict[str, Any]:
    """Retrieve variable data for a single Control4 item."""
    data = await call_director_with_retry(
        hass, entry, lambda d: d.get_item_variables(item_id)
    )
    result: dict[str, Any] = {}
    if not isinstance(data, list):
        return result
    for item in data:
        if not isinstance(item, dict) or "varName" not in item:
            continue
        val = item.get("value")
        result[item["varName"]] = None if val == "Undefined" else val
    return result


async def update_variables_for_config_entry(
    hass: HomeAssistant, entry: ConfigEntry, variable_names: Set[str]
) -> dict[int, dict[str, Any]]:
    """Retrieve bulk variable values from the Control4 Director."""
    try:
        data = await call_director_with_retry(
            hass, entry, lambda d: d.get_all_item_variable_value(variable_names)
        )
    except ValueError:
        # pyControl4 raises ValueError when the Director returns "[]" for variables
        # that do not exist on any item (e.g., some OS 2.x/3.x variable sets).
        return {}
    result_dict: defaultdict[int, dict[str, Any]] = defaultdict(dict)
    for item in data:
        if not isinstance(item, dict) or "id" not in item or "varName" not in item:
            continue
        val = item.get("value")
        result_dict[item["id"]][item["varName"]] = None if val == "Undefined" else val
    return dict(result_dict)


async def async_send_item_command(
    hass: HomeAssistant,
    entry: ConfigEntry,
    item_id: int,
    command: str,
    params: dict[str, Any] | None = None,
    is_async: bool = True,
) -> str:
    """Send a Director command to an item with automatic BadToken retry."""
    payload = params or {}
    return await call_director_with_retry(
        hass,
        entry,
        lambda d: d.send_post_request(
            f"/api/v1/items/{item_id}/commands",
            command,
            payload,
            is_async=is_async,
        ),
    )


async def async_director_get_json(
    hass: HomeAssistant, entry: ConfigEntry, uri: str
) -> Any:
    """Perform a GET request against the Director and parse JSON with token retry."""
    raw = await call_director_with_retry(
        hass, entry, lambda d: d.send_get_request(uri)
    )
    return json.loads(raw)


def _extract_valid_media_sources(device_group: Any) -> list[dict[str, Any]]:
    """Extract real media sources from an OS 2.x room media watch/listen bucket.

    Filters out empty ``{}`` entries and negative pseudo-IDs (``SPECIAL_AUDIO``
    such as ``-997`` [Now Playing], ``-998`` [Zones], ``-999`` [Browse CDs]).
    """
    if not isinstance(device_group, dict):
        return []
    visible = device_group.get("visible")
    if isinstance(visible, dict):
        visible = [visible]
    if not isinstance(visible, list):
        return []

    seen: set[int] = set()
    sources: list[dict[str, Any]] = []
    for entry in visible:
        if not isinstance(entry, dict) or "id" not in entry:
            continue
        try:
            dev_id = int(entry["id"])
        except (TypeError, ValueError):
            continue
        if dev_id <= 0 or dev_id in seen:
            continue
        if str(entry.get("type", "")).upper() == "SPECIAL_AUDIO":
            continue
        seen.add(dev_id)
        source_dict: dict[str, Any] = {"id": dev_id}
        if entry.get("name"):
            source_dict["name"] = entry["name"]
        if entry.get("type"):
            source_dict["type"] = entry["type"]
        sources.append(source_dict)
    return sources


async def async_fetch_ui_configuration(
    director: C4Director,
    all_items: list[dict[str, Any]],
    director_sw_version: str | None = None,
) -> dict[str, Any]:
    """Fetch OS 3+ UI configuration or synthesize it from OS 2.x room media endpoints."""
    major_version: int | None = None
    if director_sw_version:
        try:
            major_version = int(str(director_sw_version).split(".", 1)[0])
        except ValueError:
            major_version = None

    if major_version is None or major_version >= 3:
        try:
            ui_config = await director.get_ui_configuration()
            if isinstance(ui_config, dict) and isinstance(
                ui_config.get("experiences"), list
            ):
                return ui_config
        except (NotFound, ExpatError, C4Exception, ValueError) as err:
            _LOGGER.debug(
                "Control4 /api/v1/agents/ui_configuration unavailable (%s); "
                "falling back to per-room /api/v1/locations/rooms/{id}/media",
                err,
            )

    # OS 2.x fallback (also works if ui_configuration is missing/404 on any controller)
    rooms = [
        item
        for item in all_items
        if item.get("typeName") == "room" and item.get("id") is not None
    ]
    if not rooms:
        return {"experiences": []}

    sem = asyncio.Semaphore(_ROOM_MEDIA_CONCURRENCY)
    experiences: list[dict[str, Any]] = []

    async def _fetch_room_media(room: dict[str, Any]) -> None:
        room_id = room["id"]
        async with sem:
            try:
                if hasattr(director, "get_room_media"):
                    media = await director.get_room_media(room_id)
                else:
                    raw = await director.send_get_request(
                        f"/api/v1/locations/rooms/{room_id}/media"
                    )
                    media = json.loads(raw)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug(
                    "Unable to fetch room media for room %s: %s", room_id, err
                )
                return

        if not isinstance(media, dict):
            return

        watch_sources = _extract_valid_media_sources(media.get("watch_devices"))
        if watch_sources:
            experiences.append(
                {
                    "type": "watch",
                    "room_id": room_id,
                    "sources": {"source": watch_sources},
                }
            )
        listen_sources = _extract_valid_media_sources(media.get("listen_devices"))
        if listen_sources:
            experiences.append(
                {
                    "type": "listen",
                    "room_id": room_id,
                    "sources": {"source": listen_sources},
                }
            )

    await asyncio.gather(*(_fetch_room_media(room) for room in rooms))
    return {"experiences": experiences}


async def async_build_thermostat_room_map(
    director: C4Director, all_items: Iterable[dict[str, Any]]
) -> dict[int, str]:
    """Map thermostat item IDs to their real Control4 room names via TEMPERATURE_ID.

    On many installs (such as Heatmiser Neo on OS 2.10), all thermostats are
    physically placed in a hidden 'Hub' room while rooms bind to them via
    ``TEMPERATURE_ID``. Reading ``TEMPERATURE_ID`` in a single bulk query gives
    each thermostat its actual room name without extra per-room HTTP calls.
    """
    rooms_by_id = {
        item["id"]: item
        for item in all_items
        if item.get("typeName") == "room" and item.get("id") is not None
    }
    try:
        rows = await director.get_all_item_variable_value("TEMPERATURE_ID")
    except Exception:  # noqa: BLE001
        return {}

    room_map: dict[int, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        room_id = row.get("id")
        raw_tstat_id = row.get("value")
        if room_id not in rooms_by_id or not raw_tstat_id:
            continue
        try:
            tstat_id = int(raw_tstat_id)
        except (TypeError, ValueError):
            continue
        if tstat_id <= 0:
            continue
        room = rooms_by_id[room_id]
        room_name = room.get("name")
        if not room_name:
            continue
        # Prefer visible (non-hidden) rooms when multiple rooms reference one thermostat
        if tstat_id not in room_map or not room.get("roomHidden", False):
            room_map[tstat_id] = str(room_name)
    return room_map
