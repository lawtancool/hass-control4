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
CONF_CONNECTION_TRACKER = "connection_tracker"
CONF_CANCEL_TOKEN_REFRESH_CALLBACK = "cancel_token_refresh_callback"
CONF_TOKEN_EXPIRY = "token_expiry"
CONF_REFRESH_LOCK = "refresh_lock"
CONF_WS_CONNECTED = "ws_connected"
CONF_DIRECTOR_SW_VERSION = "director_sw_version"
CONF_DIRECTOR_MODEL = "director_model"
CONF_DIRECTOR_ALL_ITEMS = "director_all_items"
CONF_DIRECTOR_ALL_ITEMS_BY_ID = "director_all_items_by_id"
CONF_THERMOSTAT_ROOM_MAP = "thermostat_room_map"
CONF_CONTROLLER_UNIQUE_ID = "controller_unique_id"
CONF_ALARM_ARM_STATES = "alarm_arm_states"
CONF_UI_CONFIGURATION = "ui_configuration"

DEFAULT_SCAN_INTERVAL = 5
MIN_SCAN_INTERVAL = 1
DEFAULT_ALARM_ZONE_RESYNC_SEC = 60
LIGHT_SETUP_CONCURRENCY = 5

CONF_CONFIG_LISTENER = "config_listener"

CONTROL4_ENTITY_TYPE = 7

RETRY_BACKOFF_MAX_SEC = 30
SCHEDULE_REFRESH_ADVANCE_SEC = 300

SIGNAL_CONNECTION_STATE = "control4_connection_state_{entry_id}"

SERVICE_PRESS_KEYPAD_BUTTON = "press_keypad_button"
SERVICE_SET_KEYPAD_LED = "set_keypad_led"
SERVICE_SEND_COMMAND = "send_command"
