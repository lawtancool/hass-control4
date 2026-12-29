"""Advanced Lighting platform tests using pyControl4 with a mock Director."""

import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from pyControl4.error_handling import NotFound

from custom_components.control4.const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    DOMAIN,
)
from custom_components.control4.scene import async_setup_entry


class TestLightingScenes(IsolatedAsyncioTestCase):
    """Exercise discovery and commands without a controller."""

    def setUp(self):
        self.director = AsyncMock()
        self.entry = SimpleNamespace(entry_id="entry")
        self.data = {
            CONF_CONTROLLER_UNIQUE_ID: "controller-a",
            CONF_DIRECTOR: self.director,
            CONF_DIRECTOR_ALL_ITEMS: [{"id": 42, "proxy": "control4_agent_adv_lighting"}],
        }
        self.hass = SimpleNamespace(data={DOMAIN: {"entry": self.data}})

    async def discover(self, scenes):
        self.director.send_get_request.return_value = json.dumps(scenes)
        added = []
        await async_setup_entry(self.hass, self.entry, added.extend)
        return added

    async def test_missing_agent(self):
        self.data[CONF_DIRECTOR_ALL_ITEMS] = []
        self.assertEqual(await self.discover([]), [])
        self.director.send_get_request.assert_not_awaited()

    async def test_companions_duplicates_and_missing_fields(self):
        scenes = await self.discover([
            {"scene_id": 8, "name": "Movie"},
            {"scene_id": 9, "name": "Movie (Toggle)"},
            {"scene_id": 8, "name": "Movie"},
            {"scene_id": 12, "name": "Manual (Toggle)"},
            {"scene_id": 15},
            {"name": "Missing ID"},
        ])
        self.assertEqual([s.name for s in scenes], ["Movie", "Manual (Toggle)", "Scene 15"])
        self.director.send_get_request.assert_awaited_once_with(
            "/api/v1/agents/advanced_lighting"
        )

    async def test_identity(self):
        first, = await self.discover([{"scene_id": 7, "name": "Day"}])
        renamed, = await self.discover([{"scene_id": 7, "name": "Morning"}])
        self.assertEqual(first.unique_id, renamed.unique_id)
        self.data[CONF_CONTROLLER_UNIQUE_ID] = "controller-b"
        other, = await self.discover([{"scene_id": 7, "name": "Day"}])
        self.assertNotEqual(first.unique_id, other.unique_id)

    async def test_legacy_agent_and_token_renewal(self):
        self.data[CONF_DIRECTOR_ALL_ITEMS] = [
            {"control": "control4_agent_adv_lighting", "id": 65}
        ]
        scene, = await self.discover([{"scene_id": 8}])
        renewed = self.data[CONF_DIRECTOR] = AsyncMock()
        await scene.async_activate()
        self.director.send_post_request.assert_not_awaited()
        renewed.send_post_request.assert_awaited_once_with(
            "/api/v1/items/65/commands", "ACTIVATE_SCENE", {"SCENE_ID": 8}
        )

    async def test_unsupported_endpoint(self):
        self.director.send_get_request.side_effect = NotFound("Unsupported")
        self.assertEqual(await self.discover([]), [])

    async def test_transient_failure(self):
        self.director.send_get_request.side_effect = TimeoutError()
        with self.assertRaises(PlatformNotReady):
            await async_setup_entry(self.hass, self.entry, Mock())

    async def test_activation_error(self):
        scene, = await self.discover([{"scene_id": 7}])
        self.director.send_post_request.side_effect = TimeoutError()
        with self.assertRaises(HomeAssistantError):
            await scene.async_activate()
