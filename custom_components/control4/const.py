"""Constants for the Control4 integration."""

DOMAIN = "control4"

CONF_ALARM_HOME_MODE = "alarm_home_mode"
DEFAULT_ALARM_HOME_MODE = "(not set)"
CONF_ALARM_AWAY_MODE = "alarm_away_mode"
DEFAULT_ALARM_AWAY_MODE = "(not set)"
CONF_ALARM_NIGHT_MODE = "alarm_night_mode"
DEFAULT_ALARM_NIGHT_MODE = "(not set)"
CONF_ALARM_CUSTOM_BYPASS_MODE = "alarm_custom_bypass_mode"
DEFAULT_ALARM_CUSTOM_BYPASS_MODE = "(not set)"
CONF_ALARM_VACATION_MODE = "alarm_vacation_mode"
DEFAULT_ALARM_VACATION_MODE = "(not set)"

CONF_ACCOUNT = "account"
CONF_DIRECTOR = "director"
CONF_WEBSOCKET = "websocket"
CONF_CANCEL_TOKEN_REFRESH_CALLBACK = "cancel_token_refresh_callback"
CONF_DIRECTOR_SW_VERSION = "director_sw_version"
CONF_DIRECTOR_MODEL = "director_model"
CONF_DIRECTOR_ALL_ITEMS = "director_all_items"
CONF_DIRECTOR_ALL_VARIABLES = "director_all_variables"
CONF_CONTROLLER_UNIQUE_ID = "controller_unique_id"
CONF_ALARM_ARM_STATES = "alarm_arm_states"
CONF_UI_CONFIGURATION = "ui_configuration"

DEFAULT_SCAN_INTERVAL = 5
MIN_SCAN_INTERVAL = 1
ALARM_ZONE_SCAN_INTERVAL_SEC = 5

CONF_CONFIG_LISTENER = "config_listener"

CONTROL4_ENTITY_TYPE = 7
CONTROL4_DEVICE_TYPE = 6

RETRY_BACKOFF_MAX_SEC = 30
SCHEDULE_REFRESH_ADVANCE_SEC = 300

# Refreshing entities after a reconnect, when the Director may still be starting up
REFRESH_ATTEMPTS = 5
REFRESH_RETRY_SEC = 5

SERVICE_SEND_COMMAND = "send_command"
SERVICE_FIELD_COMMAND = "command"
SERVICE_FIELD_PARAMS = "params"
SERVICE_FIELD_ITEM_ID = "item_id"


def is_relay_proxy(proxy: str | None) -> bool:
    """Return whether a proxy is a relay, like relaysingle_relay_c4."""
    return isinstance(proxy, str) and (
        proxy.startswith("relaysingle_") or proxy == "cardaccess_wirelessrelay"
    )
