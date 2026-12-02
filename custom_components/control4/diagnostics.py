"""Diagnostics support for the Control4 integration."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ALARM_ARM_STATES,
    CONF_ALARM_AWAY_MODE,
    CONF_ALARM_CUSTOM_BYPASS_MODE,
    CONF_ALARM_HOME_MODE,
    CONF_ALARM_NIGHT_MODE,
    CONF_ALARM_VACATION_MODE,
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_MODEL,
    CONF_DIRECTOR_SW_VERSION,
    CONF_THERMOSTAT_ROOM_MAP,
    CONF_TOKEN_EXPIRY,
    CONF_UI_CONFIGURATION,
    CONF_WEBSOCKET,
    CONF_WS_CONNECTED,
    DOMAIN,
)

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_HOST,
    "director_bearer_token",
    "account_bearer_token",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a Control4 config entry."""
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    all_items: list[dict[str, Any]] = entry_data.get(CONF_DIRECTOR_ALL_ITEMS, [])
    ui_config: dict[str, Any] = entry_data.get(CONF_UI_CONFIGURATION) or {}
    websocket = entry_data.get(CONF_WEBSOCKET)
    token_expiry = entry_data.get(CONF_TOKEN_EXPIRY)

    proxy_counts = Counter(
        str(item.get("proxy")) for item in all_items if item.get("proxy")
    )
    type_counts = Counter(
        str(item.get("typeName")) for item in all_items if item.get("typeName")
    )
    rooms = [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "hidden": item.get("roomHidden"),
        }
        for item in all_items
        if item.get("typeName") == "room"
    ]
    keypads = [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "room": item.get("roomName"),
            "proxy": item.get("proxy"),
        }
        for item in all_items
        if item.get("type") == 7 and str(item.get("proxy", "")).startswith("keypad_")
    ]

    ws_subscribed_items = (
        len(websocket.item_callbacks)
        if websocket is not None and hasattr(websocket, "item_callbacks")
        else 0
    )

    return {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "controller": {
            "unique_id": entry_data.get(CONF_CONTROLLER_UNIQUE_ID),
            "model": entry_data.get(CONF_DIRECTOR_MODEL),
            "sw_version": entry_data.get(CONF_DIRECTOR_SW_VERSION),
            "ws_connected": bool(entry_data.get(CONF_WS_CONNECTED, False)),
            "ws_subscribed_item_count": ws_subscribed_items,
            "token_expiry": (
                token_expiry.isoformat()
                if isinstance(token_expiry, datetime)
                else None
            ),
        },
        "alarm": {
            "discovered_arm_states": sorted(
                entry_data.get(CONF_ALARM_ARM_STATES, set())
            ),
            "mapped_modes": {
                "away": entry_data.get(CONF_ALARM_AWAY_MODE),
                "home": entry_data.get(CONF_ALARM_HOME_MODE),
                "night": entry_data.get(CONF_ALARM_NIGHT_MODE),
                "vacation": entry_data.get(CONF_ALARM_VACATION_MODE),
                "custom_bypass": entry_data.get(CONF_ALARM_CUSTOM_BYPASS_MODE),
            },
        },
        "inventory": {
            "total_items": len(all_items),
            "by_type": dict(type_counts),
            "by_proxy": dict(proxy_counts),
            "rooms": rooms,
            "keypads": keypads,
            "thermostat_room_map": entry_data.get(CONF_THERMOSTAT_ROOM_MAP, {}),
            "ui_experience_count": len(ui_config.get("experiences", [])),
        },
    }
