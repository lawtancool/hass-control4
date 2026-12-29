"""Expose Control4 Advanced Lighting scenes."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientError
from pyControl4.error_handling import C4Exception, NotFound
from pyControl4.scene import ADVANCED_LIGHTING_PROXY, C4AdvancedLighting

from homeassistant.components.scene import Scene
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    DOMAIN,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Reuse the item list already fetched during controller setup."""
    data = hass.data[DOMAIN][entry.entry_id]
    for item in data[CONF_DIRECTOR_ALL_ITEMS]:
        # Older Directors report the agent under control instead of proxy.
        if ADVANCED_LIGHTING_PROXY in (item.get("proxy"), item.get("control")):
            agent_id = item["id"]
            break
    else:
        return

    try:
        scenes = await C4AdvancedLighting(data[CONF_DIRECTOR], agent_id).get_scenes()
    except NotFound:
        # Some Directors do not implement the Advanced Lighting endpoint.
        return
    except (ClientError, TimeoutError, C4Exception, ValueError) as err:
        raise PlatformNotReady("Could not load Advanced Lighting scenes") from err

    entities = {}
    for scene in scenes:
        scene_id = scene["scene_id"]
        if type(scene_id) is not int or scene_id in entities:
            continue
        name = scene.get("name") or f"Scene {scene_id}"
        entities[scene_id] = Control4LightingScene(data, agent_id, scene_id, name)
    async_add_entities(list(entities.values()))


class Control4LightingScene(Scene):
    """Activate a scene on the Director and let HA record the activation time."""

    def __init__(
        self, data: dict[str, Any], agent_id: int, scene_id: int, name: str
    ) -> None:
        """Keep scene IDs distinct across controllers and stable across renames."""
        super().__init__()
        self._data = data
        self._agent_id = agent_id
        self._scene_id = scene_id
        controller = data[CONF_CONTROLLER_UNIQUE_ID]
        self._attr_unique_id = f"{controller}_advanced_lighting_scene_{scene_id}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, controller)})

    async def async_activate(self, **kwargs: Any) -> None:
        """Use the current Director because token renewal replaces the client."""
        lighting = C4AdvancedLighting(self._data[CONF_DIRECTOR], self._agent_id)
        try:
            await lighting.activate_scene(self._scene_id)
        except (ClientError, TimeoutError, C4Exception) as err:
            raise HomeAssistantError("Could not activate Control4 scene") from err
