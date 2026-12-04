"""Platform for Control4 Advanced Lighting Scenes."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.scene import Scene
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR_ALL_ITEMS,
    DOMAIN,
)
from .director_utils import async_director_get_json, async_send_item_command

_LOGGER = logging.getLogger(__name__)


def _find_advanced_lighting_agent_id(all_items: list[dict[str, Any]]) -> int | None:
    """Locate the Advanced Lighting agent item ID on the Director."""
    for item in all_items:
        if (
            item.get("typeName") == "agent"
            and str(item.get("name", "")).strip().lower() == "advanced lighting"
            and item.get("id") is not None
        ):
            return int(item["id"])
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Control4 Advanced Lighting scenes from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    agent_id = _find_advanced_lighting_agent_id(entry_data[CONF_DIRECTOR_ALL_ITEMS])
    if agent_id is None:
        return

    try:
        scenes = await async_director_get_json(
            hass, entry, "/api/v1/agents/advanced_lighting"
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Unable to load Control4 Advanced Lighting scenes: %s", err)
        return

    if not isinstance(scenes, list):
        return

    entities: list[Control4LightingScene] = []
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        scene_id = scene.get("scene_id")
        if scene_id is None:
            scene_id = scene.get("sceneId")
        name = scene.get("name")
        if scene_id is None or not name:
            continue
        try:
            scene_id_int = int(scene_id)
        except (TypeError, ValueError):
            continue
        entities.append(
            Control4LightingScene(
                entry,
                entry_data,
                agent_id,
                scene_id_int,
                str(name),
                scene,
            )
        )

    if entities:
        async_add_entities(entities)


class Control4LightingScene(Scene):
    """Representation of a Control4 Advanced Lighting scene."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        entry_data: dict[str, Any],
        agent_id: int,
        scene_id: int,
        name: str,
        scene_data: dict[str, Any],
    ) -> None:
        self._entry = entry
        self._entry_data = entry_data
        self._agent_id = agent_id
        self._scene_id = scene_id
        controller_uid = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._attr_name = f"Lighting Scene {name}"
        self._attr_unique_id = f"{controller_uid}_adv_lighting_scene_{scene_id}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, controller_uid)})
        self._attr_extra_state_attributes = {
            "scene_id": scene_id,
            "agent_item_id": agent_id,
            "ramp_capable": scene_data.get("ramp_capable"),
        }

    async def async_activate(self, **kwargs: Any) -> None:
        """Activate the Control4 Advanced Lighting scene."""
        await async_send_item_command(
            self.hass,
            self._entry,
            self._agent_id,
            "ACTIVATE_SCENE",
            {"SCENE_ID": self._scene_id},
        )
