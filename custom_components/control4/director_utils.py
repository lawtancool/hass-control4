"""Provides data updates from the Control4 controller for platforms."""
from collections import defaultdict
from collections.abc import Set
import json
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


async def director_get_all_variables(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[int, dict[str, Any]]:
    """Retrieve the variables of all Control4 items in one request, by item id."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    # Without varnames, the Director returns every variable of every item
    data = json.loads(
        await entry_data[CONF_DIRECTOR].send_get_request("/api/v1/items/variables")
    )
    if not data:
        raise ValueError("The Director returned no variables")

    variables: defaultdict[int, dict[str, Any]] = defaultdict(dict)
    for variable in data:
        variables[variable["id"]][variable["varName"]] = variable["value"]

    # Entities also need the variables of the device they belong to, like the power use
    # of a dimmer. The Director includes those when asked for a single entity, but here
    # they are only listed for the device. An entity's parent can also be a room, whose
    # variables are not included.
    items = {item["id"]: item for item in entry_data[CONF_DIRECTOR_ALL_ITEMS]}
    for item_id, item in items.items():
        parent_id = item.get("parentId")
        if (
            item.get("type") == CONTROL4_ENTITY_TYPE
            and items.get(parent_id, {}).get("type") == CONTROL4_DEVICE_TYPE
        ):
            variables[item_id] = variables[parent_id] | variables[item_id]

    return dict(variables)


async def director_get_entry_variables(
    hass: HomeAssistant, entry: ConfigEntry, item_id: int
) -> dict:
    """Return variable data for Control4 entity. Only available while platforms are set up."""
    variables = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR_ALL_VARIABLES]
    # Copied, because entities keep it and add to it
    return dict(variables.get(item_id, {}))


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
