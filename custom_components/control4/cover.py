"""Platform for Control4 Covers (blinds/shades)."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.cover import (
	ATTR_POSITION,
	CoverEntity,
	CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from pyControl4.blind import C4Blind

from . import Control4Entity
from .const import (
	CONF_DIRECTOR,
	CONF_DIRECTOR_ALL_ITEMS,
	CONTROL4_ENTITY_TYPE,
	DOMAIN,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)

# Substrings commonly found in Control4 proxy identifiers for window coverings
_COVER_PROXY_SUBSTRINGS = (
	"shade",
	"blind",
	"windowcover",
	"curtain",
	"drap",
)

# Shades without feedback use the levels 0-1 (open/closed) or 0-2 (open/unknown/closed),
# so a larger range is needed to tell the position of a shade
_MAX_RANGE_WITHOUT_FEEDBACK = 2


def _to_int(value: Any) -> int | None:
	"""Convert a value from Control4, which can be a string."""
	try:
		return int(float(value))
	except (TypeError, ValueError):
		return None


def _to_bool(value: Any) -> bool | None:
	"""Convert a value from Control4, which can be a string or a number."""
	if value is None:
		return None
	return str(value).strip().lower() in ("true", "1", "yes")


def _blind_setup(data: Any) -> dict[str, Any]:
	"""Return the capabilities in a GET_SETUP response or WebSocket update."""
	if not isinstance(data, dict):
		return {}
	setup = data.get("blind_setup", data.get("setup", data))
	return setup if isinstance(setup, dict) else {}


@dataclass(frozen=True)
class _Levels:
	"""The levels that a shade supports. Each driver has its own range."""

	closed: int
	open: int
	closed_secondary: int | None
	unknown: int | None
	discrete_control: bool

	@classmethod
	def from_capabilities(cls, capabilities: dict[str, Any]) -> _Levels | None:
		"""Return the levels of a shade, or None if it does not report its position.

		See https://github.com/snap-one/docs-driverworks-proxyprotocol-blind
		"""
		if not _to_bool(capabilities.get("has_level")):
			return None
		# Set by drivers for shades without two-way communication
		if _to_bool(capabilities.get("always_send_level")):
			return None

		closed = _to_int(capabilities.get("level_closed", 0))
		open_ = _to_int(capabilities.get("level_open", 1))
		if closed is None or open_ is None:
			return None
		if open_ - closed <= _MAX_RANGE_WITHOUT_FEEDBACK:
			return None

		# How far past open the shade closes in the other direction, like a louver
		secondary = _to_int(capabilities.get("level_closed_secondary"))
		if _to_bool(capabilities.get("has_level_closed_secondary")) is False:
			secondary = None
		return cls(
			closed=closed,
			open=open_,
			closed_secondary=open_ + secondary if secondary and secondary > 0 else None,
			unknown=_to_int(capabilities.get("level_unknown")),
			discrete_control=bool(_to_bool(capabilities.get("level_discrete_control"))),
		)

	def to_position(self, level: int | None) -> int | None:
		"""Convert a level to a position from 0 (closed) to 100 (open)."""
		if level is None or level == self.unknown:
			return None
		if level in (self.closed, self.closed_secondary):
			return 0
		if self.closed < level <= self.open:
			fraction = (level - self.closed) / (self.open - self.closed)
		elif self.closed_secondary is not None and self.open < level < self.closed_secondary:
			fraction = (self.closed_secondary - level) / (self.closed_secondary - self.open)
		else:
			return None
		# Only a fully closed shade is at 0
		return max(1, round(fraction * 100))

	def to_level(self, position: int) -> int:
		"""Convert a position from 0 (closed) to 100 (open) to a level."""
		return self.closed + round((self.open - self.closed) * position / 100)


async def async_setup_entry(
	hass: HomeAssistant,
	entry: ConfigEntry,
	async_add_entities: AddEntitiesCallback,
) -> None:
	"""Set up Control4 covers from a config entry."""
	entry_data = hass.data[DOMAIN][entry.entry_id]
	director = entry_data[CONF_DIRECTOR]
	all_items: list[dict[str, Any]] = entry_data[CONF_DIRECTOR_ALL_ITEMS]

	# Build quick lookup by id for parent data
	items_by_id = {item.get("id"): item for item in all_items if "id" in item}

	def _is_cover_proxy(proxy_value: str | None) -> bool:
		if not proxy_value or not isinstance(proxy_value, str):
			return False
		p = proxy_value.lower()
		return any(s in p for s in _COVER_PROXY_SUBSTRINGS)

	# Identify cover entities via proxy type heuristics
	cover_items: list[dict[str, Any]] = [
		item
		for item in all_items
		if item.get("type") == CONTROL4_ENTITY_TYPE
		and item.get("id")
		and _is_cover_proxy(item.get("proxy"))
	]

	entity_list: list[Control4Cover] = []

	for item in cover_items:
		try:
			item_name = str(item["name"])
			item_id = item["id"]
			item_area = item.get("roomName")
			item_parent_id = item["parentId"]

			item_manufacturer = None
			item_device_name = None
			item_model = None

			parent = items_by_id.get(item_parent_id)
			if parent:
				item_manufacturer = parent.get("manufacturer")
				item_device_name = parent.get("name")
				item_model = parent.get("model")
		except KeyError:
			_LOGGER.exception(
				"Unknown device properties received from Control4: %s",
				item,
			)
			continue

		item_attributes = await director_get_entry_variables(hass, entry, item_id)

		capabilities = _blind_setup(item.get("capabilities"))
		try:
			# Drivers can change their capabilities, so these take priority
			setup = await director.get_item_setup(item_id)
			_LOGGER.debug("Setup of cover %s: %s", item_id, setup)
			capabilities = capabilities | _blind_setup(setup)
		except Exception as err:  # noqa: BLE001
			_LOGGER.debug("Could not get the setup of cover %s: %r", item_id, err)

		entity_list.append(
			Control4Cover(
				capabilities,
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
			)
		)

	async_add_entities(entity_list, True)


class Control4Cover(Control4Entity, CoverEntity):  # type: ignore[misc]
	"""Control4 cover (blinds/shades) entity."""

	def __init__(self, capabilities: dict[str, Any], *args: Any) -> None:
		"""Initialize a cover, with its position if the shade reports it."""
		super().__init__(*args)
		self._capabilities = capabilities
		self._level: int | None = None
		self._target_level: int | None = None
		self._moving = False
		self._update_levels()
		self._update_from_variables(self._extra_state_attributes)

	def _update_levels(self) -> None:
		"""Set what the cover supports from the capabilities of the shade."""
		self._levels = _Levels.from_capabilities(self._capabilities)
		# Without a position, keep both buttons enabled
		self._attr_assumed_state = self._levels is None
		features = (
			CoverEntityFeature.OPEN
			| CoverEntityFeature.CLOSE
			| CoverEntityFeature.STOP
		)
		if self._levels is not None and self._levels.discrete_control:
			features |= CoverEntityFeature.SET_POSITION
		self._attr_supported_features = features

	def _update_from_variables(self, variables: dict[str, Any]) -> None:
		"""Update the position from the variables of the shade."""
		if "Level" in variables:
			self._level = _to_int(variables["Level"])
		if "Target Level" in variables:
			self._target_level = _to_int(variables["Target Level"])
		if "Stopped" in variables:
			self._moving = _to_bool(variables["Stopped"]) is False

	def _update_from_notification(self, name: str, data: dict[str, Any]) -> None:
		"""Update the position from a WebSocket update.

		A shade sends its level and target when it starts to move, and its level when it stops.
		"""
		if name.lower() == "blind_setup":
			self._capabilities = self._capabilities | data
			self._update_levels()
			return
		if "level" not in data and "level_target" not in data:
			return
		if "level" in data:
			self._level = _to_int(data["level"])
		self._moving = "level_target" in data
		self._target_level = _to_int(data["level_target"]) if self._moving else self._level

	async def _update_callback(self, device, message):
		"""Update the position after a WebSocket update."""
		# Updates of the parent device are not about the position of this shade
		if device == self._idx and message and message["evtName"] == "OnDataToUI":
			data = message["data"]
			if isinstance(data, dict):
				# After a reconnect, the data is the variables of the shade
				self._update_from_variables(data)
				for name, value in data.items():
					if isinstance(value, dict):
						self._update_from_notification(name, value)
		await super()._update_callback(device, message)

	def create_api_object(self) -> C4Blind:
		"""Create a pyControl4 device object.
		This exists so the director token used is always the latest one,
		without needing to re-init the entire entity.
		"""
		return C4Blind(self.entry_data[CONF_DIRECTOR], self._idx)

	@property
	def current_cover_position(self) -> int | None:  # type: ignore[override]
		"""Return the position, or None if the shade does not report it."""
		return self._levels.to_position(self._level) if self._levels else None

	@property
	def is_closed(self) -> bool | None:  # type: ignore[override]
		"""Return whether the cover is closed, or None if the shade does not report it."""
		position = self.current_cover_position
		return None if position is None else position == 0

	def _direction(self) -> int:
		"""Return 1 if the cover is opening, -1 if it is closing, or 0."""
		if not self._levels or not self._moving:
			return 0
		if (
			self.current_cover_position is None
			or self._levels.to_position(self._target_level) is None
			or self._target_level == self._level
		):
			return 0
		# Compare levels, since a shade that closes in both directions can pass the open level
		to_open = self._levels.open - self._level
		return 1 if to_open * (self._target_level - self._level) > 0 else -1

	@property
	def is_opening(self) -> bool:  # type: ignore[override]
		"""Return whether the cover is opening."""
		return self._direction() > 0

	@property
	def is_closing(self) -> bool:  # type: ignore[override]
		"""Return whether the cover is closing."""
		return self._direction() < 0

	async def async_open_cover(self, **kwargs: Any) -> None:
		"""Open the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.open()

	async def async_close_cover(self, **kwargs: Any) -> None:
		"""Close the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.close()

	async def async_set_cover_position(self, **kwargs: Any) -> None:
		"""Move the cover to a position."""
		if self._levels is None:
			return
		c4_blind = self.create_api_object()
		await c4_blind.set_level_target(self._levels.to_level(kwargs[ATTR_POSITION]))

	async def async_stop_cover(self, **kwargs: Any) -> None:
		"""Stop the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.stop()

