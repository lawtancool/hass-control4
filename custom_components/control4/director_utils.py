"""Provides data updates from the Control4 controller for platforms."""
from collections import defaultdict
from collections.abc import AsyncIterator, Set
from contextlib import asynccontextmanager
import json
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_VARIABLES,
    CONTROL4_DEVICE_TYPE,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def director_all_variables(
    hass: HomeAssistant, entry: ConfigEntry
) -> AsyncIterator[None]:
    """Get the variables of all items in one request.

    Inside this context, director_get_entry_variables() uses the result instead of
    sending a request for each item. If the request fails, it still sends them.
    """
    entry_data = hass.data[DOMAIN][entry.entry_id]
    variables: defaultdict[int, dict[str, Any]] = defaultdict(dict)
    try:
        # Without varnames, the Director returns every variable of every item
        data = json.loads(
            await entry_data[CONF_DIRECTOR].send_get_request("/api/v1/items/variables")
        )
        for item in data:
            variables[item["id"]][item["varName"]] = item["value"]
        if not variables:
            raise ValueError("The Director returned no variables")

        # When asked for a single entity, the Director includes the variables of the
        # device it belongs to, like the power use of a dimmer. Here they are only
        # listed for the device. An entity's parent can also be a room, whose
        # variables are not included.
        items = {item["id"]: item for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]}
        for item_id, item in items.items():
            parent_id = item.get("parentId")
            if (
                item.get("type") == CONTROL4_ENTITY_TYPE
                and items.get(parent_id, {}).get("type") == CONTROL4_DEVICE_TYPE
            ):
                variables[item_id] = variables[parent_id] | variables[item_id]

        entry_data[CONF_DIRECTOR_ALL_VARIABLES] = variables
    except Exception as exc:  # noqa: BLE001
        # Only log the type, since the message can contain the whole response
        _LOGGER.warning(
            "Could not get all Control4 variables in one request (%s), "
            "getting them for each item instead",
            type(exc).__name__,
        )

    try:
        yield
    finally:
        entry_data.pop(CONF_DIRECTOR_ALL_VARIABLES, None)


async def director_get_entry_variables(
    hass: HomeAssistant, entry: ConfigEntry, item_id: int
) -> dict:
    """Retrieve variable data for Control4 entity."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    if CONF_DIRECTOR_ALL_VARIABLES in entry_data:
        # Copied, because entities keep it and add to it
        return dict(entry_data[CONF_DIRECTOR_ALL_VARIABLES].get(item_id, {}))

    data = await entry_data[CONF_DIRECTOR].get_item_variables(item_id)

    result = {}
    for item in data:
        result[item["varName"]] = item["value"]

    return result


async def update_variables_for_config_entry(
    hass: HomeAssistant, entry: ConfigEntry, variable_names: Set[str]
) -> dict[int, dict[str, Any]]:
    """Retrieve data from the Control4 director."""
    director = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR]
    data = await director.get_all_item_variable_value(variable_names)
    result_dict: defaultdict[int, dict[str, Any]] = defaultdict(dict)
    for item in data:
        result_dict[item["id"]][item["varName"]] = item["value"]
    return dict(result_dict)
