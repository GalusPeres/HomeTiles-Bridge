# Domain constants shared across integration modules.

DOMAIN = "tab5_lvgl"

CONF_BASE_TOPIC = "base_topic"
CONF_HA_PREFIX = "ha_prefix"
CONF_SCENE_MAP = "scene_map"
CONF_SCENE_MAP_TEXT = "scene_map_text"
CONF_SCENE_ENTITIES = "scene_entities"
CONF_DEVICE_ID = "device_id"
CONF_MANUFACTURER = "manufacturer"
CONF_MODEL = "model"
CONF_DEVICE_NAME = "device_name"
CONF_LOCAL_IO = "local_io"
# The panel's channels of a newer type (push buttons, rotary encoders),
# announced beside local_io: a Bridge before v0.9.12 refuses a whole local_io
# list with a type it does not know.
CONF_LOCAL_DEVICES = "local_devices"
# Pairing key (hex) of the encrypted command channel (pairing.py,
# command_channel.py); absent means unencrypted commands exactly as before.
CONF_COMMAND_PAIRING = "command_pairing_key"
# A key removed in Home Assistant, kept until the panel turned pairing off
# as well (command_channel.py sends it an unpair).
CONF_COMMAND_PAIRING_REMOVING = "command_pairing_removing"
# Discovery data keys of a pairing card: the entry whose panel asks to pair
# and the attempt (config_flow.async_step_pairing_confirm).
DISCOVERY_PAIRING_ENTRY = "pairing_entry_id"
DISCOVERY_PAIRING_ATTEMPT = "pairing_attempt"
# Unique id of a pairing card; one per entry at a time.
PAIRING_UNIQUE_ID_PREFIX = "pairing_"
# Discovery data key: the existing entry a newly announcing panel would be
# linked to once the user confirms (config_flow.async_step_adopt_confirm).
DISCOVERY_ADOPT_ENTRY = "adopt_entry_id"
# Discovery data key: the MQTT announcement was a retained one (sent before
# this start), not one the panel sent just now.
DISCOVERY_RETAINED = "announcement_retained"
# How a panel reaches the Bridge: absent means MQTT (as before), TRANSPORT_LINK
# the direct link (link_server.py, docs-dev/bridge-link.md).
CONF_TRANSPORT = "transport"
TRANSPORT_LINK = "link"
# hass.data[DOMAIN] keys (same values as in link_mqtt.py): the running link
# (link_runtime.LinkRuntime) and the ids of loaded entries that use MQTT.
DATA_LINK = "link"
DATA_MQTT_ENTRIES = "mqtt_entries"
# hass.data[DOMAIN][DATA_LINK_ONLY]: ids of panels seen over mDNS without
# MQTT and without the link (new panels). A retained MQTT announcement of
# one of them is left over and gets no card (config_flow.py).
DATA_LINK_ONLY = "link_only_panels"
# hass.data[DOMAIN][DATA_IMAGES]: the picture service of the link (images.py).
DATA_IMAGES = "images"

CONF_ENERGY_ELECTRICITY = "energy_electricity"
CONF_ENERGY_GAS = "energy_gas"
CONF_ENERGY_WATER = "energy_water"

CONF_SENSORS = "sensors"
CONF_BINARY_SENSORS = "binary_sensors"
CONF_WEATHERS = "weathers"
CONF_LIGHTS = "lights"
CONF_SWITCHES = "switches"
CONF_MEDIA_PLAYERS = "media_players"
CONF_CLIMATES = "climates"
CONF_COVERS = "covers"
CONF_CAMERAS = "cameras"
# Image entities a panel may show as its screensaver picture (images.py).
CONF_IMAGES = "images"
CONF_LOCKS = "locks"
CONF_ALARM_PANELS = "alarm_panels"
CONF_FANS = "fans"
# Vacuums a Vacuum tile may show and control (vacuum_helpers.py).
CONF_VACUUMS = "vacuums"
# Calendars a Calendar tile may show (calendar_events.py).
CONF_CALENDARS = "calendars"
# Locks and alarm panels that may be unlocked, opened or disarmed from a panel
# without a code Home Assistant checks (only settable in the Bridge options).
CONF_OPEN_WITHOUT_CODE = "open_without_code"
# Codes the Bridge itself checks for a lock or alarm panel, entity_id ->
# "1234,5678" (Bridge options): for devices that ignore a wrong code without
# an error, so Home Assistant answers ok and the panel could show neither
# "wrong code" nor the lockout.
CONF_ACCESS_CODES = "access_codes"

DEFAULT_BASE = "hometiles"
DEFAULT_PREFIX = "ha/statestream"
SERVICE_PUBLISH_SNAPSHOT = "publish_snapshot"

TOPIC_DISPLAY_BRIGHTNESS = "display_brightness"
TOPIC_SCREENSAVER_BRIGHTNESS = "screensaver_brightness"
TOPIC_DISPLAY_ROTATE = "display_rotate"
# Theme and rotation selects (capabilities display_theme, display_rotation).
TOPIC_DISPLAY_THEME = "display_theme"
TOPIC_DISPLAY_ROTATION = "display_rotation"
TOPIC_DISPLAY_SLEEP = "display_sleep"
TOPIC_SLEEP_MAINS = "sleep_mains"
# The screensaver from Home Assistant (#176, capability screensaver_control):
# ON shows it, OFF ends it and shows Home; its state is the View state's mode.
# Its time and Back to Home's take the sleep select's steps.
TOPIC_SCREENSAVER = "screensaver"
TOPIC_SCREENSAVER_AFTER = "screensaver_after"
TOPIC_HOME_AFTER = "home_after"
# An open popup's closing time (capability popup_close), the same steps.
TOPIC_POPUP_AFTER = "popup_after"
# The night mode (capability night_mode): its settings as one JSON object
# (night_mode.py).
TOPIC_NIGHT_MODE = "night_mode"
TOPIC_SENSOR_SOC = "soc_pct"

# Auto-sleep options: stable Home Assistant option keys (translated as
# entity states) and the labels the panel sends and accepts on MQTT.
SLEEP_OPTION_LABELS = {
    "5s": "5 s",
    "15s": "15 s",
    "30s": "30 s",
    "60s": "60 s",
    "5min": "5 min",
    "15min": "15 min",
    "30min": "30 min",
    "60min": "60 min",
    "never": "Nie",
}
SLEEP_OPTIONS = list(SLEEP_OPTION_LABELS)

CONFIG_TOPIC_ROOT = "tab5_lvgl/config"
CONFIG_TOPIC_SUB = f"{CONFIG_TOPIC_ROOT}/+/bridge"
HISTORY_REQUEST_SUFFIX = "history/request"
HISTORY_RESPONSE_SUFFIX = "history/response"
ENERGY_REQUEST_SUFFIX = "energy/request"
ENERGY_RESPONSE_SUFFIX = "energy/response"
WEATHER_REQUEST_SUFFIX = "weather/request"
# Home Assistant's clock for a panel without the internet (firmware from
# v0.9.14b38, HomeTiles #211).
TIME_REQUEST_SUFFIX = "time/request"
TIME_RESPONSE_SUFFIX = "time/response"

CONF_NUMBERS = "numbers"
CONF_SELECTS = "selects"
CONF_DATETIMES = "datetimes"

# On-demand still images from a panel's own camera (not CONF_CAMERAS, which
# lists Home Assistant cameras shown on the panel).
TOPIC_LOCAL_CAMERA = "local_camera"
# Below Home Assistant's CAMERA_IMAGE_TIMEOUT (10 s) so a cached frame can
# still be returned before the frontend request is abandoned.
LOCAL_CAMERA_REQUEST_TIMEOUT_S = 6.0
LOCAL_CAMERA_MIN_AGE_S = 1.5
LOCAL_CAMERA_MAX_BYTES = 256 * 1024
LOCAL_CAMERA_FRAME_INTERVAL_S = 2.0
LOCAL_CAMERA_STALE_FALLBACK_S = 60.0
LOCAL_CAMERA_WARNING_INTERVAL_S = 60.0
