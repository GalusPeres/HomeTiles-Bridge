"""Home Assistant integration for the Tab5 LVGL dashboard."""

from __future__ import annotations

import asyncio
import base64
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from ipaddress import ip_address
import json
import logging
import secrets
from time import monotonic
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import network as ha_network
from homeassistant.components import persistent_notification
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.components.weather.const import DATA_COMPONENT as WEATHER_DATA_COMPONENT
from homeassistant.components.media_player import MediaPlayerEntityFeature, async_process_play_media_url
from homeassistant.components.mqtt.models import ReceiveMessage
from homeassistant.components.recorder import get_instance
try:
  from homeassistant.components.recorder.history import get_last_state_changes
except ImportError:  # pragma: no cover - older HA fallback
  get_last_state_changes = None
try:
  from homeassistant.components.recorder.history import state_changes_during_period
except ImportError:  # pragma: no cover - older HA fallback
  state_changes_during_period = None
try:
  from homeassistant.components.recorder.statistics import statistics_during_period
except ImportError:  # pragma: no cover - older HA fallback
  statistics_during_period = None
try:
  from homeassistant.components.recorder.statistics import (
    get_display_unit as get_statistics_display_unit,
    get_metadata as get_statistics_metadata,
  )
except ImportError:  # pragma: no cover - older HA fallback
  get_statistics_display_unit = None
  get_statistics_metadata = None
try:
  from homeassistant.components.energy.data import async_get_manager as async_get_energy_manager
except ImportError:  # pragma: no cover - energy component not available
  async_get_energy_manager = None
try:
  from homeassistant.components.weather import async_get_forecasts
except Exception:  # pragma: no cover - optional weather helper
  async_get_forecasts = None
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.components.camera import async_get_image as async_get_camera_image
from homeassistant.core import Event, HomeAssistant, ServiceCall, State, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
  async_call_later,
  async_track_state_change_event,
  async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
try:
  from homeassistant.helpers.network import get_url
except Exception:  # pragma: no cover - older HA fallback
  get_url = None
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import TemperatureConverter

# Every MQTT call also reaches panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .link_runtime import LinkRuntime
from .advertise_host import CONF_ADVERTISE_HOST, advertised_host
from .listen_ports import CONF_LINK_PORT, CONF_STREAM_PORT, fixed_port
from .images import CAMERA_REFRESH_S, ImageService, ImageTopic, build_payload, content_key, render_jpeg
from .images import FILL as IMAGE_FILL
from .images import Source as ImageSource
from .tile_video import TILE_VIDEO_FPS, TILE_VIDEO_JPEG_QUALITY, TILE_VIDEO_LINGER_S, TileVideo
from .camera_sources import (
  BRIDGE_DEVICE_ID,
  DATA_CAMERA_SOURCES,
  STORE_KEY as CAMERA_SOURCES_STORE_KEY,
  SourceRegistry,
  clean_radar_source,
  clean_sources,
  frames_payload,
  parse_place_answer,
  source_entity_id,
  source_id_of,
  source_unique_id,
)
from homeassistant.helpers import translation
from .device_helpers import entry_device_info, is_bridge_entry, panel_entries
from .dashboard_actions import async_register_dashboard_actions
from .dashboard_panel import PanelRemote, undo_store_key
from .rain_radar import RainRadar, custom_source, is_rain_radar_unique_id
from .picture_store import FOLDER as PICTURE_FOLDER, OLD_FOLDER as OLD_PICTURE_FOLDER, move_old_folder
from .webcam_source import Answer as WebcamAnswer, SiteRefused, WebcamSource, http_time, url_allowed
from .binary_history import (
  BINARY_HISTORY_KIND,
  BINARY_HISTORY_RECORDER_MAX_CHANGES,
  BINARY_HISTORY_RECORDER_PAGE_SIZE,
  BINARY_HISTORY_RECORDER_RECENT_ROWS,
  BinaryHistoryRequestError,
  build_binary_history_error,
  build_binary_history_response,
  parse_binary_history_request,
)
from .binary_sensor_helpers import (
  build_binary_sensor_meta_entry,
  build_binary_sensor_state_payload,
  migrate_binary_sensor_config,
  split_binary_sensor_entities,
)
from . import calendar_events
from .calendar_events import CALENDAR_DOMAIN, REFRESH_S as CALENDAR_REFRESH_S
from .time_zone_rule import posix_rule
from .control_helpers import (
  ACTION_DOMAINS,
  SWITCH_DOMAINS,
  build_action_service_call,
  build_switch_service_call,
  build_switch_state_payload,
  entity_domain,
  panel_entity_list,
  resolve_action_entity,
  resolve_control_entity,
  scene_map_with_served,
)
from .state_history import (
  STATE_HISTORY_KIND,
  STATE_HISTORY_MAX_RESPONSE_BYTES,
  StateHistoryRequestError,
  build_state_history_error,
  build_state_history_response,
  fetch_bounded_state_history,
  parse_state_history_request,
  sensor_live_state_payload,
  sensor_state_kind,
)
from .editable_helpers import (EDITABLE_LISTS, EDITABLE_DOMAINS, NUMBER_DOMAINS, SELECT_DOMAINS, DATETIME_DOMAINS, editable_selection, domain_of, build_editable_payload, build_editable_service_call, add_number_history, MAX_CONTROL_BYTES)
from .const import (
  CONF_NUMBERS, CONF_SELECTS, CONF_DATETIMES,
  CONF_BASE_TOPIC,
  CONF_BINARY_SENSORS,
  CONF_CAMERAS,
  CONF_IMAGES,
  CONF_ALARM_PANELS,
  CONF_CLIMATES,
  CONF_COVERS,
  CONF_DEVICE_ID,
  CONF_DEVICE_NAME,
  CONF_ENERGY_ELECTRICITY,
  CONF_ENERGY_GAS,
  CONF_ENERGY_WATER,
  CONF_CALENDARS,
  CONF_FANS,
  CONF_VACUUMS,
  CONF_HA_PREFIX,
  CONF_LIGHTS,
  CONF_LOCAL_DEVICES,
  CONF_LOCAL_IO,
  CONF_LOCKS,
  CONF_MANUFACTURER,
  CONF_MEDIA_PLAYERS,
  CONF_MODEL,
  CONF_OPEN_WITHOUT_CODE,
  CONF_ACCESS_CODES,
  CONF_SCENE_MAP,
  CONF_SENSORS,
  CONF_SWITCHES,
  CONF_TRANSPORT,
  CONF_WEATHERS,
  DATA_IMAGES,
  DATA_LINK,
  DATA_MQTT_ENTRIES,
  DATA_LINK_ONLY,
  TRANSPORT_LINK,
  CONFIG_TOPIC_ROOT,
  CONFIG_TOPIC_SUB,
  DEFAULT_BASE,
  DISCOVERY_ADOPT_ENTRY,
  DISCOVERY_RETAINED,
  DISCOVERY_PAIRING_ATTEMPT,
  DISCOVERY_PAIRING_ENTRY,
  DEFAULT_PREFIX,
  DOMAIN,
  ENERGY_REQUEST_SUFFIX,
  ENERGY_RESPONSE_SUFFIX,
  HISTORY_REQUEST_SUFFIX,
  HISTORY_RESPONSE_SUFFIX,
  PAIRING_UNIQUE_ID_PREFIX,
  SERVICE_PUBLISH_SNAPSHOT,
  TIME_REQUEST_SUFFIX,
  TIME_RESPONSE_SUFFIX,
  WEATHER_REQUEST_SUFFIX,
)
from .cover_helpers import (
  build_cover_state_payload,
  cover_command_supported,
  cover_component_icon,
  normalise_cover_command,
  parse_cover_position,
)
from .climate_helpers import (
  build_climate_service_call,
  build_climate_state_payload,
)
from .access_helpers import (
  ALARM_DOMAIN,
  COMMAND_WINDOW_S as ACCESS_COMMAND_WINDOW_S,
  LOCK_DOMAIN,
  STATUS_CODE_REQUIRED,
  STATUS_FAILED,
  STATUS_LOCKED_OUT,
  STATUS_NOT_ALLOWED,
  STATUS_NOT_SECURED,
  STATUS_OK,
  STATUS_PENDING,
  STATUS_WRONG_CODE,
  ALARMO_EVENT_FAILED,
  ALARMO_EVENT_SUCCESS,
  ALARMO_PLATFORM,
  AccessError,
  AlarmoRejected,
  AnsweredAccessError,
  CodeGuard,
  access_code_matches,
  build_access_detail,
  classify_service_error,
  default_code_usable,
  parse_access_codes,
  parse_access_command,
  plan_access_call,
)
from .fan_helpers import FAN_DOMAIN, build_fan_detail, build_fan_service_call, parse_fan_command
from .vacuum_helpers import (
  VACUUM_DOMAIN,
  area_choices,
  area_measure,
  battery_level,
  build_vacuum_detail,
  build_vacuum_service_call,
  parse_vacuum_command,
  pick_companions,
  time_measure,
)
from .media_artwork import ArtworkClearGate, artwork_url, image_key, image_key_field, is_ha_media_proxy
from .media_browser import browse_arguments as media_browse_arguments, catalog_pages, normalize_result as normalize_browse_result
from .media_controls import (
  CONTROL_COMMANDS as MEDIA_CONTROL_COMMANDS,
  FEATURE_GROUPING as MEDIA_FEATURE_GROUPING,
  build_media_control_call,
  media_control_fields,
)
from .audio_stream import async_probe_camera, camera_sound_lead_ms
from .camera_stream import (
  CAMERA_BRIDGE_PROTOCOL_VERSION,
  CAMERA_RATES_SAVE_DELAY_S,
  CAMERA_RATES_STORE_KEY,
  CAMERA_STREAM_DECODE_THREADS,
  CAMERA_STREAM_FPS,
  CAMERA_STREAM_FRAMING,
  CAMERA_STREAM_HEIGHT,
  CAMERA_STREAM_TRANSPORT,
  CAMERA_STREAM_WIDTH,
  CameraStreamManager,
)
from .device_helpers import entry_device_fields, entry_device_id, entry_device_name
from .device_registry_helpers import find_entry_device, is_stale_device_entry
from .capabilities import (
  CAPABILITIES,
  merged_capabilities_data,
  normalise_capabilities,
  stale_assist,
  stale_display_controls,
  stale_internal_sensor,
  stale_timer_settings,
  stale_local_camera,
  stale_messages,
  stale_speaker,
  supports,
)
from .command_channel import (
  BridgeChannel,
  Keys as CommandKeys,
  entry_pairing_key,
  entry_removing_key,
  has_legacy_code,
  parse_status as parse_command_status,
  status_topic as command_status_topic,
  with_pairing_key,
  without_pairing,
)
from .pairing import PanelPairing
from .announcement_guard import (
  DiscoveryLimiter,
  MAX_ANNOUNCEMENT_BYTES,
  SIGNATURE_VALID,
  announcement_matches_topic,
  check_signature,
)
from .local_camera import is_local_camera_self_loop, local_camera_command_topic
from . import entity_icons
from . import entity_search
from .voice_api import async_register_voice_api
from .speaker import (
  AUDIO_RATE_SPEECH,
  AUDIO_STREAM_TRANSPORT,
  audio_command_topic,
  build_play_command,
  new_request_id,
  speaker_unique_id,
)
from .chime_audio import wav_seconds as chime_seconds
from .assist import assist_command_topic
from .panel_clock import PanelClock
from .panel_messages import messages_command_topic
from .sound_targets import (
  CHIME_SWITCH,
  DUCK_MAX_S,
  TEST_CHIME,
  RequestLimiter,
  SoundTargets,
  chime_level,
  chime_path,
  duck_volume,
  parse_request as parse_sound_request,
  play_call,
  restore_due,
  sound_status_topic,
  speaker_level,
  speakers_store_data,
  stored_speakers,
)
from .sound_view import async_register_sound_views
from .timer_host import PanelTimerHost
from .numeric_history import fetch_numeric_history_values
from .request_limits import (
  ENERGY_MAX_ACTIVE,
  ENERGY_MAX_PER_WINDOW,
  ENERGY_MAX_WAITING,
  ENERGY_UNAVAILABLE_LOG_S,
  ENERGY_YEAR_KEEP_S,
  REFRESH_MAX_ACTIVE,
  REFRESH_MAX_PER_WINDOW,
  REFRESH_MAX_WAITING,
  RequestGate,
  WEATHER_MAX_ACTIVE,
  WEATHER_MAX_PER_WINDOW,
  WEATHER_MAX_WAITING,
)
from .sun_times import sun_days, sun_entries
from .local_io import (
  LOCAL_DEVICE_TYPES,
  LOCAL_IO_HUMIDITY,
  LOCAL_IO_LED,
  LOCAL_IO_RELAY,
  LOCAL_IO_TEMPERATURE,
  entry_local_io,
  local_io_announced_entity_id,
  local_io_domain,
  local_io_legacy_collision_index,
  local_io_migration_target_entity_id,
  local_io_unique_id,
  local_io_unique_ids,
  normalise_local_devices,
  normalise_local_io,
)
from .sensor_selection import (
  clean_stored_sensor_selections,
  filter_runtime_sensor_entities,
  runtime_sensor_entity_id_candidates,
  should_import_feedback_selection,
)

_LOGGER = logging.getLogger(__name__)

# A camera's stream source keeps its sound or silence; popup, full screen and
# reopening within this time reuse the answer instead of asking FFmpeg again.
CAMERA_SOUND_PROBE_CACHE_SECONDS = 600.0

PLATFORMS = ["light", "select", "switch", "sensor", "binary_sensor", "camera", "media_player",
             "button"]
# Forwarded only for panels that announce a microphone, so Home Assistant
# loads Assist (STT, TTS, conversation) only where it can be used. The number
# platform holds only the voice timers' Timer volume.
ASSIST_PLATFORMS = ["assist_satellite", "number"]
# Forwarded only for panels whose firmware shows messages on its status card
# (the "messages" capability): one notify entity per panel.
MESSAGE_PLATFORMS = ["notify"]
# Forwarded only for panels with a push button or a rotary encoder on their I/O
# page: one event entity each.
INPUT_PLATFORMS = ["event"]
# Forwarded only for panels with the night mode (night_mode.py): its two times
# and, with the number platform, its two brightnesses.
NIGHT_PLATFORMS = ["time"]

MEDIA_COVER_MAX_BYTES = 14000
# Home Assistant sends SUBSCRIBE packets batched, a moment after async_subscribe
# returns. The start rekey waits so the panel's hello finds the subscription.
SECURE_START_REKEY_DELAY_S = 3.0
# A running pairing attempt times out and repeats the Bridge's confirm.
PAIRING_TICK_S = 1.0
# Panel history requests are a few hundred bytes of JSON.
HISTORY_REQUEST_MAX_BYTES = 2048
# Source covers from HA media_player_proxy are often 200-500 KB (HD album art);
# internet radio stations (LMS/Squeezelite) send 3 MB and more (Bridge #23).
# Pillow prepares one 240x240 cover for both the compact tile and the larger
# popup, so the source size never reaches the panel: covers take the same
# limit and time as an image entity's picture. Older firmware accepts the same
# payload fields and JPEG format and applies its existing smaller decode limit,
# so this stays backwards compatible.
MEDIA_COVER_FETCH_MAX_BYTES = 12_000_000
MEDIA_COVER_FETCH_TIMEOUT_S = 10
# An image entity's picture may be a full-size photo or screenshot.
IMAGE_PICTURE_MAX_BYTES = 12_000_000
IMAGE_PICTURE_TIMEOUT_S = 10
RAIN_RADAR_FETCH_TIMEOUT_S = 15
MEDIA_COVER_CACHE_MAX = 24
# A player's own picture (read from the entity, like HA's media_player_proxy).
MEDIA_COVER_ENTITY_TIMEOUT_S = 10
MEDIA_COVER_THUMBNAIL_SIZE = 240
MEDIA_COVER_WARNING_INTERVAL_SECONDS = 15 * 60
MEDIA_COVER_WARNING_MAX_KEYS = 64
# A Lock/Alarm service call that has not finished after this time is answered
# "pending"; it keeps running and the panel follows the entity state.
ACCESS_SERVICE_TIMEOUT_S = 10.0
# Alarmo's verdict on a code follows its service at once; at most this long.
ALARMO_EVENT_WAIT_S = 2.0
ACCESS_SEEN_MAX = 128


def _is_png_payload(data: bytes) -> bool:
  return data.startswith(b"\x89PNG\r\n\x1a\n")


def _resize_media_cover(data: bytes) -> Optional[Tuple[bytes, str]]:
  """Resize media artwork to a small JPEG payload for MQTT/display use."""
  try:
    from PIL import Image, ImageFile, ImageOps
  except Exception as err:
    _LOGGER.debug("Tab5 media cover: Pillow not available (%s)", err)
    return None

  # HA's media_player_proxy occasionally truncates the JPEG by a few bytes
  # before the EOI marker. Tell Pillow to accept partial files so we still get
  # a usable thumbnail instead of dropping the cover entirely.
  ImageFile.LOAD_TRUNCATED_IMAGES = True

  try:
    with Image.open(BytesIO(data)) as image:
      image = ImageOps.exif_transpose(image)
      image.thumbnail((MEDIA_COVER_THUMBNAIL_SIZE, MEDIA_COVER_THUMBNAIL_SIZE))

      if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        background = Image.new("RGB", image.size, (0, 0, 0))
        alpha = image.convert("RGBA").split()[-1]
        background.paste(image.convert("RGBA"), mask=alpha)
        image = background
      else:
        image = image.convert("RGB")

      # Keep the 240x240 resolution and lower only JPEG quality as needed so
      # the Base64-encoded image still fits the existing MQTT message budget.
      for quality in (84, 76, 68, 60, 52, 44, 36, 28, 22, 18):
        output = BytesIO()
        image.save(
          output,
          format="JPEG",
          quality=quality,
          optimize=False,
          progressive=False,
          subsampling=2,
        )
        resized = output.getvalue()
        if len(resized) <= MEDIA_COVER_MAX_BYTES:
          return resized, "image/jpeg"
      return resized, "image/jpeg"
  except Exception as err:
    _LOGGER.debug(
      "Tab5 media cover: resize failed (%s: %s, %s bytes input)",
      type(err).__name__,
      err,
      len(data),
    )
    return None


def _media_player_entity(hass: HomeAssistant, entity_id: str) -> Any:
  """The player entity behind entity_id, None when it is not at hand."""
  component = hass.data.get("media_player")
  entity = component.get_entity(entity_id) if hasattr(component, "get_entity") else None
  return entity if hasattr(entity, "async_get_media_image") else None


async def _async_media_player_image(entity: Any, entity_id: str) -> Tuple[bytes, str]:
  """A player's picture and its MIME type as Home Assistant's media_player_proxy
  serves them, read from the entity itself. The proxy's address is Home
  Assistant's own; over https with a certificate from a private CA the
  Bridge's request to it failed (ClientConnectorCertificateError, Bridge issue
  #10). Empty bytes when the player has no picture."""
  try:
    async with asyncio.timeout(MEDIA_COVER_ENTITY_TIMEOUT_S):
      data, content_type = await entity.async_get_media_image()
  except Exception as err:  # pragma: no cover - integration dependent
    _LOGGER.debug("Tab5 media cover: no picture from %s (%s)", entity_id, type(err).__name__)
    return b"", ""
  if not isinstance(data, (bytes, bytearray)):
    return b"", ""
  return bytes(data), (content_type if isinstance(content_type, str) else "")


# The library's thumbnails (memooox3, Bridge PR #11): small square JPEGs for
# the panel's rows, sides a multiple of 16 for the ESP32-P4 JPEG decoder.
MEDIA_THUMB_SIZE_DEFAULT = 64
MEDIA_THUMB_SIZE_MIN = 16
MEDIA_THUMB_SIZE_MAX = 128
MEDIA_THUMB_CACHE_MAX = 128
# Only thumbnail URLs this Bridge published in a catalog are fetched, so the
# panel can never make the Bridge request an arbitrary URL.
MEDIA_THUMB_ALLOWED_MAX = 1024


def _media_thumb_size(value: Any) -> int:
  try:
    size = int(value)
  except (TypeError, ValueError):
    return MEDIA_THUMB_SIZE_DEFAULT
  size = max(MEDIA_THUMB_SIZE_MIN, min(MEDIA_THUMB_SIZE_MAX, size))
  return size - (size % 16)


def _media_thumb_background(value: Any) -> Tuple[int, int, int]:
  text = str(value or "").strip().lstrip("#")
  try:
    if len(text) == 6:
      return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
  except ValueError:
    pass
  return (0x2A, 0x2A, 0x2A)


def _resize_media_thumbnail(data: bytes, size: int, background: Tuple[int, int, int]) -> Optional[bytes]:
  """The whole picture padded into a size x size JPEG (a logo is never cut);
  transparent parts take the panel's card color."""
  try:
    from PIL import Image, ImageFile, ImageOps
  except Exception:  # pragma: no cover - Pillow ships with Home Assistant
    return None
  ImageFile.LOAD_TRUNCATED_IMAGES = True
  resample = getattr(Image, "Resampling", Image).LANCZOS
  try:
    with Image.open(BytesIO(data)) as image:
      image.draft("RGB", (size * 2, size * 2))
      image = ImageOps.exif_transpose(image)
      if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, background)
        flat.paste(rgba, mask=rgba.split()[-1])
        image = flat
      else:
        image = image.convert("RGB")
      image = ImageOps.pad(image, (size, size), method=resample, color=background)
      output = BytesIO()
      image.save(output, format="JPEG", quality=80, optimize=False, progressive=False, subsampling=2)
      return output.getvalue()
  except Exception:
    return None


LIGHT_SERVICE_FIELDS = {
  "transition",
  "brightness",
  "brightness_pct",
  "rgb_color",
  "rgbw_color",
  "rgbww_color",
  "color_temp",
  "color_temp_kelvin",
  "color_name",
  "hs_color",
  "xy_color",
  "effect",
  "flash",
  "white",
  "kelvin",
}

MEDIA_COMMAND_ALIASES = {
  "on": "turn_on",
  "turn_on": "turn_on",
  "off": "turn_off",
  "turn_off": "turn_off",
  "play": "media_play",
  "media_play": "media_play",
  "pause": "media_pause",
  "media_pause": "media_pause",
  "play_pause": "media_play_pause",
  "playpause": "media_play_pause",
  "media_play_pause": "media_play_pause",
  "toggle": "media_play_pause",
  "stop": "media_stop",
  "media_stop": "media_stop",
  "next": "media_next_track",
  "next_track": "media_next_track",
  "media_next_track": "media_next_track",
  "previous": "media_previous_track",
  "previous_track": "media_previous_track",
  "prev": "media_previous_track",
  "media_previous_track": "media_previous_track",
  "volume_up": "volume_up",
  "volume_down": "volume_down",
  "volume_set": "volume_set",
  "set_volume": "volume_set",
  "mute": "volume_mute",
  "volume_mute": "volume_mute",
  "select_source": "select_source",
  "source": "select_source",
  "seek": "media_seek",
  "media_seek": "media_seek",
  "play_media": "play_media",
  "shuffle": "shuffle_set",
  "shuffle_set": "shuffle_set",
  "repeat": "repeat_set",
  "repeat_set": "repeat_set",
  "sound_mode": "select_sound_mode",
  "select_sound_mode": "select_sound_mode",
  "join": "join",
  "unjoin": "unjoin",
  "browse": "browse_media",
  "browse_media": "browse_media",
  "thumbnail": "browse_thumbnail",
  "browse_thumbnail": "browse_thumbnail",
}

SERVICE_SCHEMA = vol.Schema({vol.Optional("entry_id"): cv.string})

FORECAST_DAILY_TYPE = "daily"
FORECAST_HOURLY_TYPE = "hourly"
FORECAST_TWICE_DAILY_TYPE = "twice_daily"
FORECAST_FEATURES = {
  FORECAST_DAILY_TYPE: WeatherEntityFeature.FORECAST_DAILY,
  FORECAST_HOURLY_TYPE: WeatherEntityFeature.FORECAST_HOURLY,
  FORECAST_TWICE_DAILY_TYPE: WeatherEntityFeature.FORECAST_TWICE_DAILY,
}
FORECAST_DAILY_LIMIT = 8
FORECAST_HOURLY_PAYLOAD_LIMIT = 168
FORECAST_CACHE_TTL = timedelta(minutes=10)

_CONFIG_META_RUNTIME_FIELDS = frozenset(
  {"available", "icon", "last_changed", "state", "value"}
)


# Wait for a burst of renames (or the start of Home Assistant) to settle.
CONFIG_META_PUSH_DELAYS = (5.0,)


def _config_meta_key(state: Any) -> Tuple[str, ...]:
  """The parts of an entity's state that the configuration carries as meta."""
  attributes = getattr(state, "attributes", None) or {}
  return (
    str(getattr(state, "name", "") or ""),
    str(attributes.get("unit_of_measurement") or ""),
    str(attributes.get("device_class") or ""),
    str(attributes.get("state_class") or ""),
  )


def _config_signature(config_data: Dict[str, Any]) -> str:
  """Return a stable signature that excludes separately published runtime data."""
  stable_data: Dict[str, Any] = {}
  for section, value in config_data.items():
    if not section.endswith("_meta") or not isinstance(value, list):
      stable_data[section] = value
      continue
    stable_data[section] = [
      {
        key: item_value
        for key, item_value in item.items()
        if key not in _CONFIG_META_RUNTIME_FIELDS
      }
      if isinstance(item, dict)
      else item
      for item in value
    ]
  return json.dumps(
    stable_data,
    sort_keys=True,
    separators=(",", ":"),
    default=str,
  )


def _bridge_entry_options(hass: HomeAssistant) -> Dict[str, Any]:
  """The options of the Bridge's own entry (listen_ports.py); empty before the first panel."""
  own = next((entry for entry in hass.config_entries.async_entries(DOMAIN) if is_bridge_entry(entry)), None)
  return dict(own.options or {}) if own is not None else {}


async def async_ensure_link_runtime(hass: HomeAssistant) -> LinkRuntime:
  """Start the direct link once (docs-dev/bridge-link.md).

  async_setup starts it, and so does the setup dialog: Home Assistant sets the
  integration up only with its first entry, but the first panel already needs
  the link to pair. Without a free port the panels on MQTT keep working;
  linked panels cannot connect.
  """
  domain_data = hass.data.setdefault(DOMAIN, {"entries": {}})
  runtime = domain_data.get(DATA_LINK)
  if runtime is not None:
    return runtime
  runtime = LinkRuntime(lambda: panel_entries(hass))
  domain_data[DATA_LINK] = runtime
  await runtime.async_start(fixed_port(_bridge_entry_options(hass), CONF_LINK_PORT))
  images = _create_image_service(hass, runtime)
  domain_data[DATA_IMAGES] = images

  async def _async_stop_link(_event: Event) -> None:
    images.stop()
    await runtime.async_stop()

  domain_data["_link_stop_unsub"] = hass.bus.async_listen_once(
    EVENT_HOMEASSISTANT_STOP,
    _async_stop_link,
  )
  return runtime


def _create_image_service(hass: HomeAssistant, runtime: LinkRuntime) -> ImageService:
  """Pictures for linked panels (images.py): the covers of the players, the
  image entities and the camera still images each panel is served, cut to
  the size the panel subscribed."""

  def absolute(url: str) -> str:
    if url.startswith("/") and get_url is not None:
      try:
        base = get_url(hass, prefer_external=False, allow_internal=True, allow_external=True)
      except Exception:  # pragma: no cover - get_url may raise NoURLAvailableError
        base = None
      if isinstance(base, str) and base:
        return base.rstrip("/") + url
    return url if url.startswith(("http://", "https://")) else ""

  async def image_picture(entity_id: str, url: str) -> Optional[bytes]:
    """An image entity's picture as Home Assistant's image proxy reads it,
    from the entity itself; its address only when the entity is not at hand."""
    component = hass.data.get("image")
    entity = component.get_entity(entity_id) if hasattr(component, "get_entity") else None
    data: Optional[bytes] = None
    if entity is not None:
      try:
        async with asyncio.timeout(IMAGE_PICTURE_TIMEOUT_S):
          data = await entity.async_image()
      except Exception as err:  # pragma: no cover - integration dependent
        _LOGGER.debug("HomeTiles pictures: no picture from %s (%s)", entity_id, err)
        data = None
    elif url:
      data = await fetch(url, IMAGE_PICTURE_MAX_BYTES)
    if data and len(data) > IMAGE_PICTURE_MAX_BYTES:
      _LOGGER.info("HomeTiles pictures: the picture of %s has %d bytes, more than %d", entity_id, len(data),
                   IMAGE_PICTURE_MAX_BYTES)
      return None
    return data or None

  async def player_picture(entity_id: str, url: str) -> Optional[bytes]:
    """A player's cover: Home Assistant's own proxy address is read from the
    player itself (no request to HA's https address), other addresses (the
    upstream CDN) are downloaded; also when the player is not at hand."""
    entity = _media_player_entity(hass, entity_id) if is_ha_media_proxy(url) else None
    if entity is None:
      return await fetch(url)
    data, _content_type = await _async_media_player_image(entity, entity_id)
    if len(data) > MEDIA_COVER_FETCH_MAX_BYTES:
      _LOGGER.info("HomeTiles pictures: a picture above %d bytes was not loaded", MEDIA_COVER_FETCH_MAX_BYTES)
      return None
    return data or None

  async def camera_still(entity_id: str) -> Optional[bytes]:
    try:
      image = await async_get_camera_image(hass, entity_id)
    except Exception as err:  # pragma: no cover - camera dependent
      _LOGGER.debug("HomeTiles pictures: no still image from %s (%s)", entity_id, err)
      return None
    return image.content if image is not None else None

  def source(entity_id: str) -> Optional[ImageSource]:
    state = hass.states.get(entity_id)
    if state is None or state.state == "unavailable":
      return None
    domain = entity_domain(entity_id)
    if domain == "media_player":
      url = artwork_url(_extract_media_player_payload(state, hass))
      return ImageSource(image_key(url), lambda: player_picture(entity_id, url)) if url else None
    if domain == "image":
      # An image entity's state is the time of its last picture; "unknown"
      # when the integration does not tell, then the picture shows once.
      picture = str(state.attributes.get("entity_picture") or "")
      if not picture:
        return None
      url = absolute(picture)
      return ImageSource(content_key(f"{image_key(picture)} {state.state}".encode("utf-8")),
                         lambda: image_picture(entity_id, url))
    if domain == "camera":
      return ImageSource(None, lambda: camera_still(entity_id), CAMERA_REFRESH_S)
    return None

  def track(entities: Iterable[str], changed: Callable[[str], None]) -> Callable[[], None]:
    @callback
    def _changed(event: Event) -> None:
      changed(event.data["entity_id"])

    return async_track_state_change_event(hass, list(entities), _changed)

  async def fetch(url: str, limit: int = MEDIA_COVER_FETCH_MAX_BYTES) -> Optional[bytes]:
    try:
      session = async_get_clientsession(hass)
      async with session.get(url, timeout=IMAGE_PICTURE_TIMEOUT_S) as response:
        if response.status != 200:
          return None
        chunks: List[bytes] = []
        received = 0
        async for chunk in response.content.iter_chunked(16384):
          chunks.append(chunk)
          received += len(chunk)
          if received > limit:
            _LOGGER.info("HomeTiles pictures: a picture above %d bytes was not loaded", limit)
            return None
        return b"".join(chunks)
    except Exception as err:  # pragma: no cover - network dependent
      _LOGGER.debug("HomeTiles pictures: fetch failed (%s)", err)
      return None

  async def render(data: bytes, width: int, height: int, budget: int, fit: str,
                   backdrop: Tuple[int, int, int] = (0, 0, 0)) -> Optional[bytes]:
    return await hass.async_add_executor_job(render_jpeg, data, width, height, budget, fit, backdrop)

  def allowed(session: Any, entity_id: str) -> bool:
    lists = {
      "media_player": ("media_players",),
      "image": ("images", "vacuum_maps"),
      "camera": ("images", "cameras", "vacuum_maps"),
    }.get(entity_domain(entity_id), ())
    for bridge in hass.data.get(DOMAIN, {}).get("entries", {}).values():
      if getattr(bridge, "device_id", None) == getattr(session, "device_id", None):
        return any(entity_id in getattr(bridge, name, []) for name in lists)
    return False

  def video(session: Any, topic: str, parsed: ImageTopic) -> TileVideo:
    """A Camera tile's live picture (tile_video.py)."""

    async def join() -> Any:
      manager = hass.data.get(DOMAIN, {}).get("camera_stream_manager")
      if manager is None:
        return None
      return await manager.async_tile_video(
        parsed.entity_id, parsed.width, parsed.height, TILE_VIDEO_FPS, "cover" if parsed.fit == IMAGE_FILL else "contain",
        TILE_VIDEO_JPEG_QUALITY, TILE_VIDEO_LINGER_S,
      )

    async def still(budget: int) -> Optional[bytes]:
      data = await camera_still(parsed.entity_id)
      return await render(data, parsed.width, parsed.height, budget, parsed.fit, parsed.backdrop) if data else None

    return TileVideo(
      runtime.broker, session, topic,
      name=f"{parsed.entity_id} {parsed.width}x{parsed.height}",
      payload=lambda key, jpeg: build_payload(key, parsed.width, parsed.height, jpeg),
      join=join, still=still,
    )

  return ImageService(runtime.broker, source=source, render=render, allowed=allowed, track=track, video=video)


async def _async_keep_camera_rates(hass: HomeAssistant, manager: CameraStreamManager) -> None:
  """What FFmpeg takes each camera's frame rate for, kept over a restart: the
  sizes of a video's pictures are held by it (camera_stream.py)."""
  store: Store = Store(hass, 1, CAMERA_RATES_STORE_KEY)
  try:
    manager.load_frame_rates(await store.async_load())
  except Exception as err:  # noqa: BLE001 - only the first video of a camera is larger without it
    _LOGGER.warning("HomeTiles camera rates could not be read: %s", err)
  manager.on_frame_rates = lambda: store.async_delay_save(manager.known_frame_rates, CAMERA_RATES_SAVE_DELAY_S)


def _build_camera_sources(hass: HomeAssistant) -> SourceRegistry:
  """The Bridge's own cameras' connection to Home Assistant (camera_sources.py):
  one for all panels, so they share their pictures and their requests."""
  store: Store = Store(hass, 1, CAMERA_SOURCES_STORE_KEY)

  async def get(url: str, limit: int, public: bool) -> Any:
    """The answer's bytes; for a public address with the time its server gives it."""
    try:
      session = async_get_clientsession(hass)
      async with session.get(url, timeout=RAIN_RADAR_FETCH_TIMEOUT_S,
                             headers={"User-Agent": "HomeTiles-Bridge"}) as response:
        if public and not url_allowed(str(response.url)):
          _LOGGER.info("HomeTiles camera source: a redirect left the public internet at %s", url)
          return None
        if public and response.status in (401, 403, 429):
          raise SiteRefused(url)
        if response.status != 200:
          _LOGGER.debug("HomeTiles camera source: HTTP %s from %s", response.status, url)
          return None
        chunks: List[bytes] = []
        received = 0
        async for chunk in response.content.iter_chunked(16384):
          chunks.append(chunk)
          received += len(chunk)
          if received > limit:
            _LOGGER.info("HomeTiles camera source: an answer above %d bytes was not loaded", limit)
            return None
        data = b"".join(chunks)
        if public:
          return WebcamAnswer(data, http_time(response.headers.get("Last-Modified")))
        return data
    except SiteRefused:
      raise
    except Exception as err:  # pragma: no cover - network dependent
      _LOGGER.debug("HomeTiles camera source: fetch failed (%s)", err)
      return None

  async def fetch(url: str, limit: int) -> Optional[bytes]:
    return await get(url, limit, False)

  async def fetch_public(url: str, limit: int) -> Optional[WebcamAnswer]:
    return await get(url, limit, True)

  def format_time(when: int) -> str:
    local = dt_util.as_local(dt_util.utc_from_timestamp(when))
    return local.strftime("%H:%M" if local.date() == dt_util.now().date() else "%m-%d %H:%M")

  def location_of(spec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if "lat" in spec:
      return spec["lat"], spec["lon"]
    if "zone" in spec:
      state = hass.states.get(spec["zone"])
      if state is None or state.attributes.get("latitude") is None or state.attributes.get("longitude") is None:
        return None
      return float(state.attributes["latitude"]), float(state.attributes["longitude"])
    return hass.config.latitude, hass.config.longitude

  def first_sources() -> Tuple[Any, ...]:
    return (custom_source(registry.radar_source),) if registry.radar_source else ()

  def make_source(spec: Dict[str, Any]) -> Any:
    # Every Bridge camera keeps its pictures alike, each in its own folder.
    directory = Path(hass.config.path(PICTURE_FOLDER, spec["id"]))
    if spec["kind"] == "webcam":
      return WebcamSource(spec["url"], fetch=fetch_public, run_blocking=hass.async_add_executor_job, directory=directory)
    return RainRadar(fetch=fetch, location=lambda: location_of(spec), language=lambda: str(hass.config.language or "en"),
                     format_time=format_time, run_blocking=hass.async_add_executor_job, directory=directory,
                     first_sources=first_sources)

  def entity_name(spec: Dict[str, Any]) -> str:
    if spec["kind"] == "webcam":
      return spec.get("name") or urlsplit(spec["url"]).hostname or "Webcam"
    word = hass.data.get(DOMAIN, {}).get("_rain_radar_word") or "Rain radar"
    place = spec.get("name", "")
    if not place and "zone" in spec:
      state = hass.states.get(spec["zone"])
      place = state.name if state is not None else ""
    if not place and "lat" in spec:
      place = f"{spec['lat']:g}, {spec['lon']:g}"
    return f"{word} {place}" if place else word

  def make_entity(spec: Dict[str, Any], source: Any) -> Any:
    from .camera import HomeTilesCameraSource
    return HomeTilesCameraSource(spec, source, entity_name(spec))

  async def remove_entity(source_id: str) -> None:
    registry_entries = er.async_get(hass)
    entity_id = registry_entries.async_get_entity_id("camera", DOMAIN, source_unique_id(source_id))
    if entity_id:
      registry_entries.async_remove(entity_id)

  registry = SourceRegistry(load=store.async_load, save=store.async_save, make_source=make_source,
                            make_entity=make_entity, remove_entity=remove_entity)

  async def search_places(query: str) -> List[Tuple[str, str, str, float, float]]:
    url = "https://geocoding-api.open-meteo.com/v1/search?" + urlencode(
      {"name": query, "count": 8, "language": str(hass.config.language or "en"), "format": "json"})
    return parse_place_answer(await fetch(url, 256 * 1024))

  hass.data[DOMAIN]["_search_places"] = search_places
  return registry


async def _async_rain_radar_word(hass: HomeAssistant) -> str:
  """The radar's name in Home Assistant's language; places follow it."""
  try:
    language = str(hass.config.language or "en")
    texts = await translation.async_get_translations(hass, language, "entity", [DOMAIN])
    return texts.get(f"component.{DOMAIN}.entity.camera.rain_radar.name") or "Rain radar"
  except Exception:  # pragma: no cover - only the name depends on it
    return "Rain radar"


async def _async_setup_bridge_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
  """The Bridge's own entry: a device and the cameras that belong to no panel."""
  dr.async_get(hass).async_get_or_create(
    config_entry_id=entry.entry_id, identifiers={(DOMAIN, BRIDGE_DEVICE_ID)},
    name="HomeTiles Bridge", manufacturer="HomeTiles", model="Bridge",
  )
  # Bridge betas up to v0.9.8b4 made one radar per panel.
  registry_entries = er.async_get(hass)
  for item in list(registry_entries.entities.values()):
    if item.platform == DOMAIN and item.domain == "camera" and is_rain_radar_unique_id(item.unique_id):
      registry_entries.async_remove(item.entity_id)
  hass.data[DOMAIN].setdefault("platforms", {})[entry.entry_id] = ["camera"]
  await hass.config_entries.async_forward_entry_setups(entry, ["camera"])
  return True


def _register_assistant_tools(hass: HomeAssistant) -> None:
  """The panels' pages for assistants (dashboard_llm.py). An extra: another
  shape of Home Assistant's helper leaves the panels themselves working."""
  try:
    from .dashboard_llm import async_register_dashboard_api

    async_register_dashboard_api(hass)
  except Exception:  # noqa: BLE001
    _LOGGER.exception("HomeTiles tools for assistants are not available in this Home Assistant")


async def async_setup(hass: HomeAssistant, config: Dict[str, Any]) -> bool:
  """Set up the integration namespace and service."""
  domain_data = hass.data.setdefault(DOMAIN, {"entries": {}})
  # Loaded entries whose panel still uses MQTT; while it is empty, MQTT gets
  # no publishes at all (link_mqtt.py).
  domain_data.setdefault(DATA_MQTT_ENTRIES, set())
  if DATA_CAMERA_SOURCES not in domain_data:
    await hass.async_add_executor_job(move_old_folder, Path(hass.config.path(OLD_PICTURE_FOLDER)),
                                      Path(hass.config.path(PICTURE_FOLDER)))
    domain_data[DATA_CAMERA_SOURCES] = _build_camera_sources(hass)
    await domain_data[DATA_CAMERA_SOURCES].async_load()
    domain_data["_rain_radar_word"] = await _async_rain_radar_word(hass)
  if not any(is_bridge_entry(entry) for entry in hass.config_entries.async_entries(DOMAIN)):
    # It sets itself up, nothing to enter (config_flow.async_step_system).
    hass.async_create_task(hass.config_entries.flow.async_init(DOMAIN, context={"source": "system"}, data={}))

  await async_ensure_link_runtime(hass)
  async_register_dashboard_actions(hass)
  _register_assistant_tools(hass)

  if "camera_stream_manager" not in domain_data:
    camera_stream_manager = CameraStreamManager(hass)
    domain_data["camera_stream_manager"] = camera_stream_manager
    await _async_keep_camera_rates(hass, camera_stream_manager)
    try:
      await camera_stream_manager.async_start_tcp_server(
        fixed_port(_bridge_entry_options(hass), CONF_STREAM_PORT))
    except OSError as err:
      # Camera video is optional. A listener failure must not prevent state,
      # cover or control traffic from continuing over MQTT.
      _LOGGER.error("HomeTiles camera LAN TCP server could not start: %s", err)

    async def _async_stop_camera_server(_event: Event) -> None:
      await camera_stream_manager.async_shutdown()

    domain_data["_camera_stream_stop_unsub"] = hass.bus.async_listen_once(
      EVENT_HOMEASSISTANT_STOP,
      _async_stop_camera_server,
    )

  # The per-panel LLM API for voice assistants (voice_api.py).
  async_register_voice_api(hass, domain_data)

  if not hass.services.has_service(DOMAIN, SERVICE_PUBLISH_SNAPSHOT):
    async def handle_service(call: ServiceCall) -> None:
      bridge = _resolve_bridge(hass, call.data.get("entry_id"))
      if bridge is None:
          raise HomeAssistantError("No Tab5 LVGL entry configured")
      await bridge.async_publish_snapshot()

    hass.services.async_register(
      DOMAIN,
      SERVICE_PUBLISH_SNAPSHOT,
      handle_service,
      schema=SERVICE_SCHEMA,
    )

  async def _handle_bridge_config(msg: ReceiveMessage) -> None:
    raw_payload = msg.payload
    if not raw_payload:
      return  # A cleared retained announcement.
    if len(raw_payload) > MAX_ANNOUNCEMENT_BYTES:
      if _announcement_log_due(hass, "oversized"):
        _LOGGER.warning("HomeTiles Bridge ignored an oversized announcement on %s", msg.topic)
      return
    try:
      payload = json.loads(raw_payload)
    except (ValueError, TypeError):
      if _announcement_log_due(hass, "invalid"):
        _LOGGER.warning("HomeTiles Bridge ignored an invalid announcement on %s", msg.topic)
      return
    if not isinstance(payload, dict):
      return
    await _async_process_bridge_config(
      hass, payload, topic=msg.topic, raw_payload=raw_payload,
      retained=bool(getattr(msg, "retain", False)),
    )

  if "_config_unsub" not in domain_data:
    domain_data["_config_handler"] = _handle_bridge_config
    await _async_subscribe_announcements(hass)

  return True


async def _async_subscribe_announcements(hass: HomeAssistant) -> None:
  """Listen to the panels' announcements, on MQTT too as soon as it is there."""
  domain_data = hass.data[DOMAIN]
  on_mqtt = mqtt.mqtt_ready(hass)
  before = domain_data.get("_config_unsub")
  if before is not None and (domain_data.get("_config_on_mqtt") or not on_mqtt):
    return
  domain_data["_config_on_mqtt"] = on_mqtt
  domain_data["_config_unsub"] = await mqtt.async_subscribe(
    hass,
    CONFIG_TOPIC_SUB,
    domain_data["_config_handler"],
  )
  if before is not None:
    before()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
  """Create the bridge instance for a config entry."""
  if is_bridge_entry(entry):
    return await _async_setup_bridge_entry(hass, entry)
  if entry_transport(entry) != TRANSPORT_LINK:
    if not await mqtt.async_wait_ready(hass):
      raise ConfigEntryNotReady("MQTT is set up in Home Assistant, but it has not started yet")
    await _async_subscribe_announcements(hass)
  device_reg = dr.async_get(hass)
  device = entry_device_fields(entry)
  device_reg.async_get_or_create(config_entry_id=entry.entry_id, **device)
  for sensor_entry in panel_entries(hass):
    _cleanup_persisted_runtime_sensor_entities(hass, sensor_entry)
  # Der Entry-Titel wird sonst nur einmal bei der Ersterstellung gesetzt und
  # danach nie wieder - anders als der Geraetename oben, der bei jedem Setup
  # frisch berechnet wird. Ohne diesen Abgleich laufen beide Namen auseinander
  # (sichtbar als zwei verschiedene Labels uebereinander in der Geraete-Liste),
  # sobald sich am Default-/Fallback-Namen mal etwas aendert.
  if entry.title != device["name"]:
    hass.config_entries.async_update_entry(entry, title=device["name"])
  _remove_stale_local_io_entities(hass, entry)
  _migrate_local_io_entity_ids(hass, entry)
  if has_legacy_code(entry):
    # v0.7.1b1/b2 stored a typed pairing code. Pairing now compares a number,
    # and the firmware drops its old record too, so both run unencrypted.
    _LOGGER.warning(
      "HomeTiles Bridge removed the old pairing code of %s; set up encryption on the display again "
      "(Settings > System > Security > Encrypt)", entry.title,
    )
    hass.config_entries.async_update_entry(
      entry, data=without_pairing(entry.data), options=without_pairing(entry.options),
    )
  mqtt_entries = hass.data[DOMAIN].setdefault(DATA_MQTT_ENTRIES, set())
  if entry_transport(entry) == TRANSPORT_LINK:
    mqtt_entries.discard(entry.entry_id)
    # Its announcement from the MQTT days would offer the panel as new again
    # once this entry is deleted. In the background: MQTT may come up later.
    hass.async_create_background_task(
      mqtt.async_clear_mqtt_announcement(hass, entry_device_id(entry)),
      f"{DOMAIN} clear MQTT announcement {entry.entry_id}",
    )
  else:
    mqtt_entries.add(entry.entry_id)
  bridge = Tab5Bridge(hass, entry)
  await bridge.async_setup()
  hass.data[DOMAIN]["entries"][entry.entry_id] = bridge
  entry.async_on_unload(entry.add_update_listener(_async_update_listener))
  platforms = entry_platforms(entry)
  # Unload must name exactly the platforms that were set up, even when the
  # announced capabilities changed in between.
  hass.data[DOMAIN].setdefault("platforms", {})[entry.entry_id] = platforms
  await hass.config_entries.async_forward_entry_setups(entry, platforms)
  sources = hass.data[DOMAIN].get(DATA_CAMERA_SOURCES)
  if sources is not None:
    entry.async_on_unload(sources.add_listener(bridge.on_camera_source_changed))
  await bridge.async_publish_config_to_device()
  return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
  """Migrate legacy generic sensor selections to dedicated entity lists."""
  if entry.version > 2:
    return False
  if entry.version == 2:
    return True

  data, options, changed = migrate_binary_sensor_config(
    entry.data,
    entry.options,
    sensor_key=CONF_SENSORS,
    binary_sensor_key=CONF_BINARY_SENSORS,
  )
  update: Dict[str, Any] = {"version": 2}
  if changed:
    update["data"] = data
    update["options"] = options
  hass.config_entries.async_update_entry(entry, **update)
  _LOGGER.info(
    "HomeTiles Bridge migrated config entry %s to version 2",
    entry.entry_id,
  )
  return True


def _preserved_user_sensor_ids(hass: HomeAssistant, entry: ConfigEntry | None,
                               incoming_data: Dict[str, Any] | None = None) -> set[str]:
  """Preserve explicit selections unless their owning panel removes support."""
  if entry is None:
    return set()
  protected = set((entry.data or {}).get("user_sensor_selections", []))
  registry = er.async_get(hass)
  for owner in panel_entries(hass):
    data = merged_capabilities_data(owner)
    if owner.entry_id == entry.entry_id and incoming_data:
      data.update(incoming_data)
    expected = {local_io_unique_id(entry_device_id(owner), item)
                for item in [*data.get(CONF_LOCAL_IO, entry_local_io(owner)), *data.get(CONF_LOCAL_DEVICES, [])]
                if isinstance(item, dict) and "type" in item and "id" in item}
    for entity_id in tuple(protected):
      entity = registry.async_get(entity_id)
      if (entity is None or entity.platform != DOMAIN or entity.domain != "sensor"
          or entity.config_entry_id != owner.entry_id):
        continue
      unique_id = entity.unique_id or ""
      obsolete = (unique_id not in expected if "_local_io_" in unique_id
                  else stale_internal_sensor(unique_id, data))
      if obsolete:
        protected.remove(entity_id)
  return protected


def _runtime_managed_sensor_entity_ids(
  hass: HomeAssistant,
  entry: ConfigEntry | None,
  incoming_data: Dict[str, Any] | None = None,
) -> set[str]:
  """Resolve exact sensor IDs that the integration adds at runtime."""
  registry = er.async_get(hass)
  protected = _preserved_user_sensor_ids(hass, entry, incoming_data)
  owned_entity_ids: set[str] = set()
  device_labels: List[str] = []
  announced_entity_ids: set[str] = set()
  local_io_descriptors: List[Dict[str, Any]] = []

  if entry is not None:
    merged = dict(entry.data or {})
    if entry.options:
      merged.update(entry.options)
    device_labels.extend(
      [
        entry.title,
        entry_device_name(entry),
        merged.get(CONF_DEVICE_NAME),
        merged.get(CONF_MODEL),
        merged.get(CONF_DEVICE_ID),
      ]
    )
    local_io_descriptors.extend(entry_local_io(entry))
    for registry_entry in registry.entities.values():
      if (
        registry_entry.config_entry_id == entry.entry_id
        and registry_entry.domain == "sensor"
        and registry_entry.platform == DOMAIN
        and registry_entry.entity_id
      ):
        owned_entity_ids.add(registry_entry.entity_id)

  if incoming_data is not None:
    device_labels.extend(
      [
        incoming_data.get(CONF_DEVICE_NAME),
        incoming_data.get(CONF_MODEL),
        incoming_data.get(CONF_DEVICE_ID),
      ]
    )
    if CONF_LOCAL_IO in incoming_data:
      local_io_descriptors.extend(
        normalise_local_io(incoming_data.get(CONF_LOCAL_IO))
      )

  labels = _unique_entities(
    [str(label).strip() for label in device_labels if str(label or "").strip()]
  )
  for descriptor in local_io_descriptors:
    if descriptor.get("type") not in (LOCAL_IO_TEMPERATURE, LOCAL_IO_HUMIDITY):
      continue
    if announced_entity_id := local_io_announced_entity_id(descriptor):
      announced_entity_ids.add(announced_entity_id)
    announced_entity_ids.update(descriptor.get("legacy_entity_ids", []))
    sensor_name = str(descriptor.get("name") or "").strip()
    if sensor_name:
      object_id = slugify(sensor_name)
      if object_id:
        announced_entity_ids.add(f"sensor.{object_id}")
      for label in labels:
        object_id = slugify(f"{label} {sensor_name}")
        if object_id:
          announced_entity_ids.add(f"sensor.{object_id}")

  candidates = runtime_sensor_entity_id_candidates(
    labels,
    owned_entity_ids,
    announced_entity_ids,
    slugify,
  )

  # A historic candidate may since have been claimed by another integration.
  # Keep that entity selectable unless it still belongs to this config entry.
  result: set[str] = set()
  for entity_id in candidates:
    registry_entry = registry.async_get(entity_id)
    if entity_id in protected:
      continue
    if registry_entry is None:
      result.add(entity_id)
      continue
    if entry is not None and (
      registry_entry.config_entry_id == entry.entry_id
      and registry_entry.domain == "sensor"
      and registry_entry.platform == DOMAIN
    ):
      result.add(entity_id)
  return result


def _cleanup_persisted_runtime_sensor_entities(
  hass: HomeAssistant,
  entry: ConfigEntry,
) -> None:
  """Repair sensor selections affected by the firmware feedback loop."""
  runtime_entity_ids = set()
  for owner in panel_entries(hass):
    runtime_entity_ids.update(_runtime_managed_sensor_entity_ids(hass, owner))
  protected = _preserved_user_sensor_ids(hass, entry)
  runtime_entity_ids.difference_update(protected)
  data, options, data_changed, options_changed, removed_count = (
    clean_stored_sensor_selections(
      entry.data, entry.options, CONF_SENSORS, runtime_entity_ids
    )
  )
  for storage, is_options in ((data, False), (options, True)):
    selected = storage.get("user_sensor_selections")
    if selected is not None:
      cleaned = [entity_id for entity_id in selected if entity_id in protected]
      if cleaned != selected:
        storage["user_sensor_selections"] = cleaned
        if is_options:
          options_changed = True
        else:
          data_changed = True
  if not data_changed and not options_changed:
    return

  update: Dict[str, Any] = {}
  if data_changed:
    update["data"] = data
  if options_changed:
    update["options"] = options
  hass.config_entries.async_update_entry(entry, **update)
  _LOGGER.info(
    "HomeTiles Bridge removed %s stale runtime sensor selection(s) from %s",
    removed_count,
    entry.entry_id,
  )


def dashboard_reachable(entry: ConfigEntry) -> bool:
  """Pages, tiles and a screenshot from Home Assistant: firmware that can, on
  the direct link (dashboard_panel.py)."""
  return entry_transport(entry) == TRANSPORT_LINK and supports(merged_capabilities_data(entry), "dashboard")


def entry_platforms(entry: ConfigEntry) -> List[str]:
  """Platforms to forward for this panel's announced capabilities."""
  platforms = list(PLATFORMS)
  if supports(merged_capabilities_data(entry), "audio_input"):
    platforms.extend(ASSIST_PLATFORMS)
  elif supports(merged_capabilities_data(entry), "timers"):
    # A panel without a microphone keeps timers too: its Timer volume.
    platforms.append("number")
  if supports(merged_capabilities_data(entry), "messages"):
    platforms.extend(MESSAGE_PLATFORMS)
  if dashboard_reachable(entry):
    platforms.append("image")
  types = {item["type"] for item in entry_local_io(entry)}
  if types & {"button", "encoder"}:
    platforms.extend(INPUT_PLATFORMS)
  # An LED strip's speed and the night mode's brightnesses.
  night = supports(merged_capabilities_data(entry), "night_mode")
  if night:
    platforms.extend(NIGHT_PLATFORMS)
  if (LOCAL_IO_LED in types or night) and "number" not in platforms:
    platforms.append("number")
  return platforms


def _remove_stale_local_io_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
  """Remove registry entries for channels no longer announced by firmware."""
  device_id = entry_device_id(entry)
  merged = merged_capabilities_data(entry)
  local_io_announced = CONF_LOCAL_IO in merged
  legacy_temperature_id = f"{device_id}_external_temperature"
  expected = {
    unique_id
    for descriptor in entry_local_io(entry)
    for unique_id in local_io_unique_ids(device_id, descriptor)
  }
  registry = er.async_get(hass)
  stale: List[str] = []
  for entity in registry.entities.values():
    if entity.config_entry_id != entry.entry_id or entity.platform != DOMAIN:
      continue
    unique_id = entity.unique_id or ""
    # Match by the integration-owned delimiter rather than only the current
    # device ID. The fallback adoption path may replace a provisional device
    # ID; entities created under that old ID must not remain as registry orphans.
    if (entity.domain == "sensor" and "_local_io_" not in unique_id
        and stale_internal_sensor(unique_id, merged)):
      stale.append(entity.entity_id)
    elif "_local_io_" in unique_id and unique_id not in expected:
      stale.append(entity.entity_id)
    elif (entity.domain in ("camera", "switch") and "_local_io_" not in unique_id
          and stale_local_camera(unique_id, merged)):
      # The panel withdrew its own camera (opt-in off, sensor missing or
      # older firmware); a registry orphan would stay unavailable forever.
      # The camera's pause switch shares the camera's unique ID suffix.
      stale.append(entity.entity_id)
    elif entity.domain == "media_player" and stale_speaker(unique_id, merged):
      # The panel no longer announces its speaker (codec missing or older
      # firmware).
      stale.append(entity.entity_id)
    elif entity.domain == "notify" and stale_messages(unique_id, merged):
      # The panel no longer announces its status card's messages.
      stale.append(entity.entity_id)
    elif (entity.domain in ("assist_satellite", "button", "select", "switch")
          and stale_assist(unique_id, entity.domain, merged)):
      # The panel no longer announces its microphone.
      stale.append(entity.entity_id)
    elif (entity.domain in ("select", "switch")
          and stale_display_controls(unique_id, entity.domain, merged)):
      # The theme and rotation selects follow the panel's announcement; the
      # old 180 degree switch goes once the panel offers its rotation steps.
      stale.append(entity.entity_id)
    elif (entity.domain in ("select", "number")
          and stale_timer_settings(unique_id, entity.domain, merged)):
      # The panel keeps the timer's sound and volume on its Audio page (user
      # 2026-12-13): Home Assistant's Timer sound and Timer volume go.
      stale.append(entity.entity_id)
    elif entity.domain == "select" and unique_id.endswith("_sleep_battery"):
      # Auto-sleep on battery was a leftover: no panel has a battery sleep
      # profile, the firmware copies the one standby time (Bridge v0.9.4).
      stale.append(entity.entity_id)
    elif local_io_announced and (
      unique_id == legacy_temperature_id
      or unique_id.endswith("_external_temperature")
    ):
      stale.append(entity.entity_id)
  for entity_id in stale:
    registry.async_remove(entity_id)
    _LOGGER.info("HomeTiles local I/O entity removed: %s", entity_id)


def _migrate_local_io_entity_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
  """Apply firmware-announced IDs to unmodified local I/O registry entries.

  An entity ID is only moved when its current value is one of the deterministic
  IDs Home Assistant generated from the device and original entity names. This
  deliberately leaves user-renamed IDs alone. New registry entities get the
  same target from the entity ID suggestion made before platform registration.
  """
  registry = er.async_get(hass)
  by_unique_id = {
    entity.unique_id: entity
    for entity in registry.entities.values()
    if entity.config_entry_id == entry.entry_id
    and entity.platform == DOMAIN
    and entity.unique_id
  }
  for descriptor in entry_local_io(entry):
    target_entity_id = local_io_announced_entity_id(descriptor)
    if target_entity_id is None:
      continue
    unique_id = local_io_unique_id(entry_device_id(entry), descriptor)
    reg_entry = by_unique_id.get(unique_id)
    if reg_entry is None or reg_entry.domain != local_io_domain(descriptor["type"]):
      continue
    if reg_entry.entity_id == target_entity_id:
      continue
    if not _is_default_local_io_entity_id(
      hass, registry, entry, reg_entry, descriptor
    ):
      _LOGGER.info(
        "HomeTiles local I/O entity %s was renamed by the user; keeping it",
        reg_entry.entity_id,
      )
      continue
    migration_target_entity_id = local_io_migration_target_entity_id(
      reg_entry.entity_id,
      target_entity_id,
      descriptor.get("legacy_entity_ids", []),
    )
    if reg_entry.entity_id == migration_target_entity_id:
      continue
    if registry.async_get(migration_target_entity_id) is not None:
      _LOGGER.warning(
        "HomeTiles local I/O entity ID %s is already in use; keeping %s",
        migration_target_entity_id,
        reg_entry.entity_id,
      )
      continue
    try:
      registry.async_update_entity(
        reg_entry.entity_id,
        new_entity_id=migration_target_entity_id,
      )
      _LOGGER.info(
        "HomeTiles local I/O entity migration: %s -> %s",
        reg_entry.entity_id,
        migration_target_entity_id,
      )
    except (ValueError, TypeError) as err:
      _LOGGER.warning(
        "HomeTiles local I/O entity migration failed for %s -> %s: %s",
        reg_entry.entity_id,
        migration_target_entity_id,
        err,
      )


def _is_default_local_io_entity_id(
  hass: HomeAssistant,
  registry: Any,
  entry: ConfigEntry,
  reg_entry: Any,
  descriptor: Dict[str, Any],
) -> bool:
  """Return whether an existing ID matches a known integration default."""
  if not _local_io_registry_metadata_matches(entry, reg_entry, descriptor):
    return False

  # Current HA can regenerate the integration-provided ID from registry
  # metadata while accounting for custom area/device/entity naming settings.
  # If an older supported HA does not expose that helper, use the legacy
  # deterministic forms below.
  regenerate = getattr(registry, "async_regenerate_entity_id", None)
  if callable(regenerate) and getattr(reg_entry, "name", None) is None:
    try:
      if regenerate(reg_entry) == reg_entry.entity_id:
        # Numeric suffixes of explicit legacy suggestions need the stable
        # multi-entry proof below. Otherwise the result changes when the first
        # colliding entry is migrated and frees the unsuffixed base ID.
        if not any(
          local_io_legacy_collision_index(
            reg_entry.entity_id, legacy_entity_id
          ) is not None
          for legacy_entity_id in descriptor.get("legacy_entity_ids", [])
        ):
          return True
    except (AttributeError, TypeError, ValueError):
      pass

  domain = local_io_domain(descriptor["type"])
  for legacy_entity_id in descriptor.get("legacy_entity_ids", []):
    if (
      reg_entry.entity_id == legacy_entity_id
      and _local_io_registry_suggestion_matches(
        reg_entry, descriptor, legacy_entity_id
      )
    ):
      return True

  if _is_legacy_local_io_collision_id(
    hass, registry, entry, reg_entry, descriptor
  ):
    return True

  entity_name = (reg_entry.original_name or descriptor["name"] or "").strip()
  if not entity_name:
    return False

  # With has_entity_name=True Home Assistant combines the device and entity
  # names. The name-only form covers registry entries created by older HA
  # versions or before the device registry entry was available.
  device_names = {
    str(entry_device_name(entry) or "").strip(),
    str(entry.title or "").strip(),
  }
  object_ids = {slugify(entity_name)}
  object_ids.update(
    slugify(f"{device_name} {entity_name}")
    for device_name in device_names
    if device_name
  )

  # Firmware versions that first announced explicit local-I/O entity IDs used
  # the hidden channel ID as the visible suffix, for example
  # switch.m5stacks_tab5_relay_1. The channel ID remains the stable MQTT and
  # Home Assistant unique-ID key, but newer firmware derives the visible suffix
  # from the user-facing name instead. Recognise only deterministic legacy
  # forms so genuinely user-renamed registry IDs remain untouched.
  channel_object_id = slugify(str(descriptor.get("id") or ""))
  if channel_object_id:
    announced_entity_id = local_io_announced_entity_id(descriptor)
    if announced_entity_id:
      announced_domain, announced_object_id = announced_entity_id.split(".", 1)
      announced_name_slug = _firmware_entity_slug(descriptor.get("name"))
      name_suffix = f"_{announced_name_slug}" if announced_name_slug else ""
      if (
        announced_domain == domain
        and name_suffix
        and announced_object_id.endswith(name_suffix)
      ):
        device_object_id = announced_object_id[:-len(name_suffix)]
        if device_object_id:
          object_ids.add(f"{device_object_id}_{channel_object_id}")

  return reg_entry.entity_id in {
    f"{domain}.{object_id}" for object_id in object_ids if object_id
  }


def _is_legacy_local_io_collision_id(
  hass: HomeAssistant,
  registry: Any,
  entry: ConfigEntry,
  reg_entry: Any,
  descriptor: Dict[str, Any],
) -> bool:
  """Return whether HA added a numeric collision suffix to a legacy ID."""
  if not _local_io_registry_metadata_matches(entry, reg_entry, descriptor):
    return False

  for legacy_entity_id in descriptor.get("legacy_entity_ids", []):
    collision_index = local_io_legacy_collision_index(
      reg_entry.entity_id, legacy_entity_id
    )
    if collision_index is None:
      continue

    # Home Assistant stores the integration-provided suggestion separately
    # from the final entity ID. A prior failed migration may already have
    # refreshed it to the new target, so both integration-owned values are
    # accepted; an unrelated user-selected base is not.
    if not _local_io_registry_suggestion_matches(
      reg_entry, descriptor, legacy_entity_id
    ):
      continue

    owner_count = _legacy_local_io_alias_owner_count(
      hass, registry, entry, descriptor, legacy_entity_id
    )
    if collision_index <= owner_count:
      return True
  return False


def _local_io_registry_suggestion_matches(
  reg_entry: Any,
  descriptor: Dict[str, Any],
  legacy_entity_id: str,
) -> bool:
  """Verify that HA stored an integration-owned object-ID suggestion."""
  target_entity_id = local_io_announced_entity_id(descriptor)
  if target_entity_id is None:
    return False
  target_object_id = target_entity_id.split(".", 1)[1]
  legacy_object_id = legacy_entity_id.split(".", 1)[1]
  return getattr(reg_entry, "suggested_object_id", None) in {
    legacy_object_id,
    target_object_id,
  }


def _legacy_local_io_alias_owner_count(
  hass: HomeAssistant,
  registry: Any,
  entry: ConfigEntry,
  descriptor: Dict[str, Any],
  legacy_entity_id: str,
) -> int:
  """Count verified HomeTiles entries which announced the same legacy ID."""
  owners = {entry.entry_id}
  for candidate_entry in panel_entries(hass):
    if candidate_entry.entry_id in owners:
      continue
    for candidate_descriptor in entry_local_io(candidate_entry):
      if (
        candidate_descriptor["type"] != descriptor["type"]
        or candidate_descriptor["id"] != descriptor["id"]
      ):
        continue
      candidate_legacy_ids = candidate_descriptor.get("legacy_entity_ids", [])
      if (
        legacy_entity_id not in candidate_legacy_ids
        and local_io_announced_entity_id(candidate_descriptor) != legacy_entity_id
      ):
        continue
      candidate_unique_id = local_io_unique_id(
        entry_device_id(candidate_entry), candidate_descriptor
      )
      candidate_registry_entry = next(
        (
          item
          for item in registry.entities.values()
          if item.config_entry_id == candidate_entry.entry_id
          and item.platform == DOMAIN
          and item.unique_id == candidate_unique_id
          and item.domain == local_io_domain(candidate_descriptor["type"])
        ),
        None,
      )
      if candidate_registry_entry is None or not _local_io_registry_metadata_matches(
        candidate_entry, candidate_registry_entry, candidate_descriptor
      ):
        continue
      owners.add(candidate_entry.entry_id)
      break
  return len(owners)


def _local_io_registry_metadata_matches(
  entry: ConfigEntry,
  reg_entry: Any,
  descriptor: Dict[str, Any],
) -> bool:
  """Verify registry ownership and immutable local-I/O identity metadata."""
  expected_unique_id = local_io_unique_id(entry_device_id(entry), descriptor)
  expected_name = str(descriptor.get("name") or "").strip()
  original_name = str(getattr(reg_entry, "original_name", None) or "").strip()
  return (
    reg_entry.config_entry_id == entry.entry_id
    and reg_entry.platform == DOMAIN
    and reg_entry.unique_id == expected_unique_id
    and reg_entry.domain == local_io_domain(descriptor["type"])
    and bool(getattr(reg_entry, "device_id", None))
    and getattr(reg_entry, "has_entity_name", False) is True
    and getattr(reg_entry, "name", None) is None
    and bool(expected_name)
    and original_name == expected_name
  )


def _firmware_entity_slug(value: Any) -> str:
  """Return the ASCII slug used by firmware for announced entity IDs."""
  result = []
  separator_pending = False
  for character in str(value or ""):
    if "A" <= character <= "Z":
      character = chr(ord(character) + (ord("a") - ord("A")))
    if "a" <= character <= "z" or "0" <= character <= "9":
      if separator_pending and result:
        result.append("_")
      result.append(character)
      separator_pending = False
    elif result:
      separator_pending = True
  return "".join(result)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
  """Unload a config entry."""
  if is_bridge_entry(entry):
    sources = hass.data[DOMAIN].get(DATA_CAMERA_SOURCES)
    unloaded = await hass.config_entries.async_unload_platforms(entry, ["camera"])
    if unloaded and sources is not None:
      sources.detach()
      await sources.async_stop()
    return unloaded
  bridge: Tab5Bridge | None = hass.data[DOMAIN]["entries"].get(entry.entry_id)
  platforms = hass.data[DOMAIN].get("platforms", {}).get(entry.entry_id, PLATFORMS)
  unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)
  if unload_ok:
    hass.data[DOMAIN].get("platforms", {}).pop(entry.entry_id, None)
  if unload_ok and bridge is not None:
    await bridge.async_unload()
    hass.data[DOMAIN]["entries"].pop(entry.entry_id, None)
  if unload_ok:
    hass.data[DOMAIN].get(DATA_MQTT_ENTRIES, set()).discard(entry.entry_id)
  return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
  """A removed panel on the direct link loses its connection at once."""
  if is_bridge_entry(entry):
    return
  await Store(hass, 1, panel_entities_store_key(entry.entry_id)).async_remove()
  await Store(hass, 1, sound_targets_store_key(entry.entry_id)).async_remove()
  await Store(hass, 1, undo_store_key(entry.entry_id)).async_remove()
  sources = hass.data.get(DOMAIN, {}).get(DATA_CAMERA_SOURCES)
  if sources is not None:
    await sources.async_forget_panel(str(entry_device_id(entry)))
  runtime = hass.data.get(DOMAIN, {}).get(DATA_LINK)
  device_id = entry_device_id(entry)
  if runtime is not None and device_id:
    runtime.server.disconnect(str(device_id))


def panel_entities_store_key(entry_id: str) -> str:
  """Storage of a panel's last entity declaration (Tab5Bridge)."""
  return f"{DOMAIN}.panel_entities.{entry_id}"


def sound_targets_store_key(entry_id: str) -> str:
  """Storage of a panel's last speaker list (Tab5Bridge, sound_targets.py)."""
  return f"{DOMAIN}.sound_targets.{entry_id}"


def entry_transport(entry: ConfigEntry) -> Optional[str]:
  """TRANSPORT_LINK for a panel on the direct link; None for MQTT."""
  data = dict(entry.data or {})
  if entry.options:
    data.update(entry.options)
  return data.get(CONF_TRANSPORT)


async def async_remove_config_entry_device(
  hass: HomeAssistant,
  config_entry: ConfigEntry,
  device_entry: dr.DeviceEntry,
) -> bool:
  """Allow Home Assistant to remove a stale HomeTiles registry device."""
  # A manually created entry initially uses its config-entry ID, then adopts
  # the firmware-announced device ID after the first bridge-config message.
  # The old registry device is stale; the current identifier must stay owned.
  if is_bridge_entry(config_entry):
    return False
  return is_stale_device_entry(
    device_entry.identifiers,
    (DOMAIN, entry_device_id(config_entry)),
  )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
  """Reload when the config entry is updated."""
  await hass.config_entries.async_reload(entry.entry_id)


def _resolve_bridge(hass: HomeAssistant, entry_id: Optional[str]) -> Optional["Tab5Bridge"]:
  entries = hass.data.get(DOMAIN, {}).get("entries", {})
  if not entries:
    return None

  if entry_id:
    return entries.get(entry_id)

  # Fallback to the first (and typically only) entry
  return next(iter(entries.values()))


def _energy_prefs_as_before(prefs: Any) -> Any:
  """Energy preferences in the form from before Home Assistant 2027.1.

  Home Assistant 2027.1 keeps the sources under "sources" and every device in
  one "devices" list, each with its resource. The energy readers use the form
  from before: "energy_sources" and the "device_consumption" lists.
  """
  if not isinstance(prefs, dict) or "energy_sources" in prefs or not isinstance(prefs.get("sources"), list):
    return prefs
  source_types = {
    ("electricity", "meter"): "grid",
    ("electricity", "production"): "solar",
    ("electricity", "storage"): "battery",
    ("electricity", "home"): "home",
    ("gas", "meter"): "gas",
    ("water", "meter"): "water",
    ("heat", "meter"): "heat",
  }
  device_keys = {
    "electricity": "device_consumption",
    "gas": "device_consumption_gas",
    "water": "device_consumption_water",
    "heat": "device_consumption_heat",
  }
  out = {key: value for key, value in prefs.items() if key not in ("sources", "devices")}
  out["energy_sources"] = [
    {**source, "type": source_types[(source.get("resource"), source.get("type"))]}
    for source in prefs["sources"]
    if isinstance(source, dict) and (source.get("resource"), source.get("type")) in source_types
  ]
  for key in device_keys.values():
    out[key] = []
  for device in prefs.get("devices") or []:
    if isinstance(device, dict) and device.get("resource") in device_keys:
      out[device_keys[device["resource"]]].append(dict(device))
  return out


class _OpenedCommand:
  """A decrypted panel command, shaped like the MQTT message the handlers read."""

  __slots__ = ("topic", "payload", "qos", "retain")

  def __init__(self, topic: str, payload: str) -> None:
    self.topic = topic
    self.payload = payload
    self.qos = 0
    self.retain = False


class Tab5Bridge:
  """Copies Home Assistant state to the Tab5 MQTT topics."""

  def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
    self.hass = hass
    self.entry = entry

    data = dict(entry.data or {})
    if entry.options:
      # Options override stored data (HA keeps UI edits in entry.options).
      data.update(entry.options)
    self.device_id = data.get(CONF_DEVICE_ID)
    self.base_topic = _normalise_topic(data.get(CONF_BASE_TOPIC, DEFAULT_BASE), DEFAULT_BASE)
    self.ha_prefix = _normalise_topic(data.get(CONF_HA_PREFIX, DEFAULT_PREFIX), DEFAULT_PREFIX)
    self._advertise_host = str(data.get(CONF_ADVERTISE_HOST) or "").strip()
    raw_sensors = _unique_entities(list(data.get(CONF_SENSORS, [])))
    raw_binary_sensors = _unique_entities(
      list(data.get(CONF_BINARY_SENSORS, []))
    )
    raw_weathers = _unique_entities(list(data.get(CONF_WEATHERS, [])))
    legacy_weathers, legacy_sensors = _split_weather_entities(raw_sensors)
    legacy_binary_sensors, configured_sensors = split_binary_sensor_entities(
      legacy_sensors
    )
    configured_binary_sensors, _ = split_binary_sensor_entities(
      raw_binary_sensors
    )
    self.weathers = _unique_entities(legacy_weathers + raw_weathers)
    self._configured_sensors: List[str] = configured_sensors
    self.sensors: List[str] = []
    self.binary_sensors: List[str] = _unique_entities(
      configured_binary_sensors + legacy_binary_sensors
    )
    self.lights: List[str] = _unique_entities(list(data.get(CONF_LIGHTS, [])))
    self.switches: List[str] = _unique_entities(list(data.get(CONF_SWITCHES, [])))
    self.media_players: List[str] = _unique_entities(list(data.get(CONF_MEDIA_PLAYERS, [])))
    self.climates: List[str] = _unique_entities(list(data.get(CONF_CLIMATES, [])))
    self.numbers = editable_selection(data.get(CONF_NUMBERS, []), EDITABLE_LISTS["numbers"])
    self.selects = editable_selection(data.get(CONF_SELECTS, []), EDITABLE_LISTS["selects"])
    self.datetimes = editable_selection(data.get(CONF_DATETIMES, []), EDITABLE_LISTS["datetimes"])
    self.covers: List[str] = _unique_entities(list(data.get(CONF_COVERS, [])))
    self.cameras: List[str] = _unique_entities(list(data.get(CONF_CAMERAS, [])))
    self.images: List[str] = _unique_entities(list(data.get(CONF_IMAGES, [])))
    self.locks: List[str] = _unique_entities(list(data.get(CONF_LOCKS, [])))
    self.alarm_panels: List[str] = _unique_entities(list(data.get(CONF_ALARM_PANELS, [])))
    self.fans: List[str] = _unique_entities(list(data.get(CONF_FANS, [])))
    self.vacuums: List[str] = _unique_entities(list(data.get(CONF_VACUUMS, [])))
    # Entities of each vacuum's own device the Vacuum tile shows beside it
    # (vacuum_helpers.pick_companions), the vacuum of each companion sensor,
    # and the maps served with their vacuum (images.py).
    self._vacuum_companions: Dict[str, Dict[str, Optional[str]]] = {}
    self._vacuum_of_companion: Dict[str, str] = {}
    self.vacuum_maps: List[str] = []
    self._vacuum_refresh_cancel = None
    self._unsub_vacuum_registry = None
    # Calendars a Calendar tile shows; their events travel on the retained
    # `events` topic (calendar_events.py, _async_publish_calendar_events).
    self.calendars: List[str] = _unique_entities(list(data.get(CONF_CALENDARS, [])))
    # Scenes, scripts and buttons a Scene tile may run by its entity id
    # (released ones and, with a Web Admin password, declared ones).
    self.scenes: List[str] = []
    # Locks and alarm panels that may be unlocked/opened/disarmed without a
    # code Home Assistant checks (access_helpers.plan_access_call).
    self.open_without_code: List[str] = _unique_entities(list(data.get(CONF_OPEN_WITHOUT_CODE, [])))
    # Codes the Bridge checks itself per lock or alarm panel (options).
    self.access_codes: Dict[str, List[str]] = _access_codes_of(data)
    self.tracked_entities: List[str] = []
    self._media_cover_cache: Dict[str, Dict[str, Any]] = {}
    self._media_cover_warning_last: Dict[Tuple[str, str], float] = {}
    self._media_publish_generation: Dict[str, int] = {}
    # The library's thumbnails: finished payloads and the URLs published in
    # catalogs (insertion ordered, oldest first).
    self._media_thumb_cache: Dict[str, str] = {}
    self._media_thumb_allowed: Dict[str, None] = {}
    self._media_artwork_gate = ArtworkClearGate()
    self._media_artwork_timers: Dict[str, Any] = {}
    self.scene_map: Dict[str, str] = {
      (alias or "").lower(): entity
      for alias, entity in (data.get(CONF_SCENE_MAP, {}) or {}).items()
    }
    self.config_topic = f"{CONFIG_TOPIC_ROOT}/{self.device_id}/bridge/apply" if self.device_id else None
    self.icons_topic = f"{CONFIG_TOPIC_ROOT}/{self.device_id}/bridge/icons" if self.device_id else None
    self.history_request_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{HISTORY_REQUEST_SUFFIX}" if self.device_id else None
    )
    self.history_response_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{HISTORY_RESPONSE_SUFFIX}" if self.device_id else None
    )
    self.weather_request_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{WEATHER_REQUEST_SUFFIX}" if self.device_id else None
    )
    self.energy_request_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{ENERGY_REQUEST_SUFFIX}" if self.device_id else None
    )
    self.energy_response_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{ENERGY_RESPONSE_SUFFIX}" if self.device_id else None
    )
    # The time for a panel without the internet (panel_clock.py).
    self.time_request_topic = (
      f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{TIME_REQUEST_SUFFIX}" if self.device_id else None
    )
    self._panel_clock = PanelClock()
    self._unsub_time = None
    self._unsub_state = None
    self._device_ip: str | None = None
    # Camera sound (audio_stream.py): the camera whose sound is wanted, the
    # task that starts it and whether a stream source has sound (cached).
    self._camera_sound_entity: str | None = None
    self._camera_sound_task: asyncio.Task | None = None
    self._camera_sound_probes: dict[str, tuple[Any, float]] = {}
    self._unsub_connected = None
    self._unsub_ip = None
    self._unsub_scene = None
    self._unsub_light = None
    self._unsub_switch = None
    self._unsub_value = None
    self._editable_seen = {}
    self._editable_session = self.hass.data.setdefault(DOMAIN, {}).setdefault("editable_session", secrets.token_hex(16))
    self._unsub_media = None
    self._unsub_climate = None
    self._unsub_cover = None
    self._unsub_camera = None
    self._unsub_fan = None
    self._unsub_vacuum = None
    # Lock/Alarm command ids within their deadline (replay guard). The code
    # guard of this panel lives in hass.data (_code_guard).
    self._access_seen: Dict[str, float] = {}
    self._unsub_secure = None
    self._unsub_secure_status = None
    # Encrypted panel commands (command_channel.py); None keeps the plain
    # command topics exactly as before. A key removed in Home Assistant keeps
    # a "removing" channel until the panel confirmed that it turned pairing off.
    self._command_channel: Optional[BridgeChannel] = None
    pairing_key = entry_pairing_key(entry)
    removing_key = entry_removing_key(entry)
    if pairing_key or removing_key:
      self._command_channel = BridgeChannel(
        pairing_key or removing_key, self.base_topic, clock=monotonic, removing=not pairing_key,
      )
    self._unsub_start_rekey = None
    # Pairing by number (pairing.py). Its state outlives a reload of the
    # entry, which storing the key causes.
    self._pairing = _panel_pairing(self.hass, entry.entry_id, self.base_topic)
    self._unsub_pair = None
    self._unsub_pairing_tick = None
    self._answering_flow_id: Optional[str] = None
    # The speakers the panel's sounds play on (sound_targets.py): what its
    # Audio page sent last; panels without one keep their own speaker.
    self.sound_targets = SoundTargets()
    # The list as the panel sent it (before the release check), kept on
    # disk: after a restart of Home Assistant the panel may send it before
    # this entry listens (user 2026-12-13: the speakers did nothing until a
    # switch on the Audio page was flipped).
    # The panel's pages and tiles (dashboard_panel.py), while it can answer.
    self.dashboard_remote: Optional[PanelRemote] = None
    self._sound_request: Optional[SoundTargets] = None
    self._sound_request_saved: Optional[str] = None
    self._sound_store = Store(hass, 1, sound_targets_store_key(entry.entry_id))
    self._sound_limiter = RequestLimiter()
    self._unsub_sound = None
    # Speakers lowered while a sound plays or Assist runs: entity -> (saved,
    # lowered volume), and why they are down ("assist", "sound"); they go
    # back once nothing holds them.
    self._ducked: Dict[str, Tuple[float, float]] = {}
    self._duck_holds: set = set()
    self._duck_cancel = None
    self._duck_sound_cancel = None
    # Timers of a panel without the Assist satellite (timer_host.py).
    self._timer_host: Optional[PanelTimerHost] = None
    self.command_status: Dict[str, Any] = {"state": "unknown", "kid": None}
    self._secure_log_at: Dict[str, float] = {}
    self._history_gate = RequestGate(monotonic)
    self._refresh_gate = RequestGate(
      monotonic, max_active=REFRESH_MAX_ACTIVE, max_per_window=REFRESH_MAX_PER_WINDOW,
      max_waiting=REFRESH_MAX_WAITING,
    )
    self._energy_gate = RequestGate(
      monotonic, max_active=ENERGY_MAX_ACTIVE, max_per_window=ENERGY_MAX_PER_WINDOW,
      max_waiting=ENERGY_MAX_WAITING,
    )
    # The year's closed months (_async_handle_energy_request).
    self._energy_year_kept: dict[str, Any] | None = None
    self._weather_gate = RequestGate(
      monotonic, max_active=WEATHER_MAX_ACTIVE, max_per_window=WEATHER_MAX_PER_WINDOW,
      max_waiting=WEATHER_MAX_WAITING,
    )
    self._unsub_request = None
    self._unsub_history = None
    self._unsub_weather = None
    self._unsub_energy = None
    self._runtime_setup_complete = False
    self._config_refresh_handles: List = []
    self._config_refresh_pending = 0
    self._config_publish_lock = asyncio.Lock()
    self._last_config_signature: Optional[str] = None
    self._icon_cache: Dict[str, str] = {}
    self._config_meta_cache: Dict[str, Tuple[str, ...]] = {}
    # The paired panel's declaration of every entity it uses
    # (entity_search.py): {"lists", "secured", "own"}, None before the first.
    # Kept with the pairing's key id, so a restart serves the tiles before the
    # panel declares again.
    self._panel_declaration: Optional[Dict[str, Any]] = None
    self._declaration_logged = False
    # Every entry's releases with the panel's own entities: what the panel may
    # use without a Web Admin password (search, declared entities).
    self._released: Dict[str, List[str]] = {}
    self._declaration_parts = entity_search.DeclarationParts()
    # The rain radar while this panel's camera popup shows it.
    self._camera_history_entity: Optional[str] = None
    self._source_status: Optional[Dict[str, str]] = None
    self._panel_entities_store = Store(hass, 1, panel_entities_store_key(entry.entry_id))
    self._icon_refresh_handle = None
    self._forecast_cache: Dict[Tuple[str, str], Tuple[datetime, List[Dict[str, Any]]]] = {}
    self._weather_subscriptions = {}
    self._weather_pending = set()
    self._weather_initial_updates = {}
    self._weather_update_task = None
    self._unsub_weather_started = None
    self._unsub_weather_stop = None
    self._weather_last_payload: Dict[str, str] = {}
    self._calendar_pending: set = set()
    self._calendar_refresh_handle = None
    self._calendar_task = None
    self._unsub_calendar_interval = None
    self._calendar_last_payload: Dict[str, str] = {}
    self._weather_revision: Dict[str, int] = {}
    self._refresh_runtime_entity_lists()

  def _resolve_internal_sensor_entities(self) -> List[str]:
    """Find all integration-owned sensor entities for this Tab5 entry."""
    registry = er.async_get(self.hass)
    result: List[str] = []
    for entry in registry.entities.values():
      if entry.config_entry_id != self.entry.entry_id:
        continue
      if entry.domain != "sensor":
        continue
      if entry.disabled_by is not None:
        continue
      if entry.entity_id:
        result.append(entry.entity_id)
    return _unique_entities(result)

  def _camera_sources(self) -> Optional[SourceRegistry]:
    return self.hass.data.get(DOMAIN, {}).get(DATA_CAMERA_SOURCES)

  def _resolve_camera_source_entities(self) -> List[str]:
    """The Bridge's cameras this panel uses: always released, so they work without
    a Web Admin password and without anything set up in the Bridge."""
    sources = self._camera_sources()
    if sources is None:
      return []
    return [source_entity_id(item) for item in sources.source_ids_of(str(entry_device_id(self.entry)))]

  def _resolve_local_io_entities(self, domain: str, channel_type: str) -> List[str]:
    """Resolve integration-owned local I/O entity IDs in descriptor order."""
    expected = [
      local_io_unique_id(entry_device_id(self.entry), descriptor)
      for descriptor in entry_local_io(self.entry)
      if descriptor["type"] == channel_type
    ]
    if not expected:
      return []

    registry = er.async_get(self.hass)
    by_unique_id: Dict[str, str] = {}
    for entity in registry.entities.values():
      if entity.config_entry_id != self.entry.entry_id:
        continue
      if entity.domain != domain or entity.disabled_by is not None:
        continue
      if entity.unique_id and entity.entity_id:
        by_unique_id[entity.unique_id] = entity.entity_id
    return [by_unique_id[item] for item in expected if item in by_unique_id]

  def _own_io_sensor(self, asked: str) -> Optional[Tuple[Optional[str], str]]:
    """The entity of a sensor on this panel's own pins and the unit the panel
    reads it in, or None for any other entity.

    The panel asks by the ID it announced. Home Assistant can know the sensor
    by another one: renamed there, or with _2 for the second panel of a model,
    whose announced ID is the first panel's sensor.
    """
    for descriptor in entry_local_io(self.entry):
      if descriptor["type"] not in (LOCAL_IO_TEMPERATURE, LOCAL_IO_HUMIDITY):
        continue
      if asked != local_io_announced_entity_id(descriptor) and asked not in descriptor.get("legacy_entity_ids", ()):
        continue
      unique_id = local_io_unique_id(entry_device_id(self.entry), descriptor)
      return er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, unique_id), descriptor["unit"]
    return None

  def _collect_all_entries_entities(self, entries: Optional[Iterable[ConfigEntry]] = None) -> Dict[str, Any]:
    """Merge entity lists from all config entries in this integration (or
    from `entries`)."""
    all_sensors: List[str] = []
    all_binary_sensors: List[str] = []
    all_lights: List[str] = []
    all_switches: List[str] = []
    all_media_players: List[str] = []
    all_climates: List[str] = []
    all_numbers: List[str] = []
    all_selects: List[str] = []
    all_datetimes: List[str] = []
    all_covers: List[str] = []
    all_cameras: List[str] = []
    all_images: List[str] = []
    all_weathers: List[str] = []
    all_locks: List[str] = []
    all_alarm_panels: List[str] = []
    all_fans: List[str] = []
    all_vacuums: List[str] = []
    all_calendars: List[str] = []
    all_open_without_code: List[str] = []
    all_access_codes: Dict[str, List[str]] = {}
    all_scene_map: Dict[str, str] = {}
    for entry in entries if entries is not None else panel_entries(self.hass):
      data = dict(entry.data or {})
      if entry.options:
        data.update(entry.options)
      raw_sensors = _unique_entities(list(data.get(CONF_SENSORS, [])))
      raw_binary_sensors = _unique_entities(
        list(data.get(CONF_BINARY_SENSORS, []))
      )
      raw_weathers = _unique_entities(list(data.get(CONF_WEATHERS, [])))
      legacy_weathers, legacy_sensors = _split_weather_entities(raw_sensors)
      legacy_binary_sensors, sensors = split_binary_sensor_entities(
        legacy_sensors
      )
      binary_sensors, _ = split_binary_sensor_entities(raw_binary_sensors)
      weathers = _unique_entities(legacy_weathers + raw_weathers)
      all_sensors.extend(sensors)
      all_binary_sensors.extend(binary_sensors)
      all_binary_sensors.extend(legacy_binary_sensors)
      all_lights.extend(list(data.get(CONF_LIGHTS, [])))
      all_switches.extend(list(data.get(CONF_SWITCHES, [])))
      all_media_players.extend(list(data.get(CONF_MEDIA_PLAYERS, [])))
      all_climates.extend(list(data.get(CONF_CLIMATES, [])))
      all_numbers.extend(editable_selection(data.get(CONF_NUMBERS, []), EDITABLE_LISTS["numbers"]))
      all_selects.extend(editable_selection(data.get(CONF_SELECTS, []), EDITABLE_LISTS["selects"]))
      all_datetimes.extend(editable_selection(data.get(CONF_DATETIMES, []), EDITABLE_LISTS["datetimes"]))
      all_covers.extend(list(data.get(CONF_COVERS, [])))
      all_cameras.extend(list(data.get(CONF_CAMERAS, [])))
      all_images.extend(list(data.get(CONF_IMAGES, [])))
      all_locks.extend(list(data.get(CONF_LOCKS, [])))
      all_alarm_panels.extend(list(data.get(CONF_ALARM_PANELS, [])))
      all_fans.extend(list(data.get(CONF_FANS, [])))
      all_vacuums.extend(list(data.get(CONF_VACUUMS, [])))
      all_calendars.extend(list(data.get(CONF_CALENDARS, [])))
      all_open_without_code.extend(list(data.get(CONF_OPEN_WITHOUT_CODE, [])))
      for entity_id, codes in _access_codes_of(data).items():
        all_access_codes.setdefault(entity_id, codes)
      all_weathers.extend(weathers)
      for alias, entity in (data.get(CONF_SCENE_MAP, {}) or {}).items():
        if alias and entity:
          all_scene_map.setdefault((alias or "").lower(), entity)
    return {
      "sensors": _unique_entities(all_sensors),
      "binary_sensors": _unique_entities(all_binary_sensors),
      "lights": _unique_entities(all_lights),
      "switches": _unique_entities(all_switches),
      "media_players": _unique_entities(all_media_players),
      "climates": _unique_entities(all_climates),
      "numbers": _unique_entities(all_numbers),
      "selects": _unique_entities(all_selects),
      "datetimes": _unique_entities(all_datetimes),
      "covers": _unique_entities(all_covers),
      "cameras": _unique_entities(all_cameras),
      "images": [item for item in _unique_entities(all_images) if entity_domain(item) == "image"],
      "weathers": _unique_entities(all_weathers),
      "locks": [item for item in _unique_entities(all_locks) if entity_domain(item) == LOCK_DOMAIN],
      "alarm_panels": [
        item for item in _unique_entities(all_alarm_panels) if entity_domain(item) == ALARM_DOMAIN
      ],
      "fans": [item for item in _unique_entities(all_fans) if entity_domain(item) == FAN_DOMAIN],
      "vacuums": [item for item in _unique_entities(all_vacuums) if entity_domain(item) == VACUUM_DOMAIN],
      "calendars": [item for item in _unique_entities(all_calendars) if entity_domain(item) == CALENDAR_DOMAIN],
      "open_without_code": _unique_entities(all_open_without_code),
      "access_codes": all_access_codes,
      "scene_map": all_scene_map,
    }

  def _refresh_runtime_entity_lists(self) -> None:
    """Keep runtime sensor/tracked lists in sync — merges from all entries."""
    previous_tracked = tuple(self._state_watch_entities())
    merged = self._collect_all_entries_entities()
    internal_sensors = self._resolve_internal_sensor_entities()
    local_temperatures = self._resolve_local_io_entities(
      "sensor", LOCAL_IO_TEMPERATURE
    )
    local_relays = self._resolve_local_io_entities("switch", LOCAL_IO_RELAY)
    local_humidities = self._resolve_local_io_entities("sensor", LOCAL_IO_HUMIDITY)
    local_strips = self._resolve_local_io_entities("light", LOCAL_IO_LED)
    camera_sources = self._resolve_camera_source_entities()

    def lists_of(source: Dict[str, Any]) -> Dict[str, List[str]]:
      # Releases of a set of entries with this panel's own entities.
      return {
        "sensors": _unique_entities(source["sensors"] + internal_sensors + local_temperatures + local_humidities),
        "binary_sensors": source["binary_sensors"], "lights": _unique_entities(source["lights"] + local_strips),
        "switches": _unique_entities(source["switches"] + local_relays),
        "media_players": source["media_players"], "climates": source["climates"],
        "numbers": source["numbers"], "selects": source["selects"], "datetimes": source["datetimes"],
        "covers": source["covers"], "cameras": _unique_entities(source["cameras"] + camera_sources),
        "images": source["images"],
        "weathers": source["weathers"],
        "locks": source["locks"], "alarm_panels": source["alarm_panels"], "fans": source["fans"],
        "vacuums": source["vacuums"],
        "calendars": source["calendars"],
        "scenes": _unique_entities(list(source["scene_map"].values())),
      }

    # A panel that declares everything it uses gets its own entry's releases
    # and its declared entities, not every panel's releases (entity_search.py).
    declaration = self._panel_declaration
    mine = self._collect_all_entries_entities([self.entry]) if declaration and declaration.get("own") else merged
    self._released = lists_of(merged)
    for name, items in entity_search.served_lists(self._released, lists_of(mine), declaration).items():
      setattr(self, name, items)
    self._configured_sensors = mine["sensors"]
    self.open_without_code = merged["open_without_code"]
    self.access_codes = merged["access_codes"]
    self.scene_map = scene_map_with_served(merged["scene_map"], self.scenes)
    self.tracked_entities = _unique_entities(
      self.sensors
      + self.binary_sensors
      + self.lights
      + self.switches
      + self.media_players
      + self.climates
      + self.numbers
      + self.selects
      + self.datetimes
      + self.covers
      + self.weathers
      + self.locks
      + self.alarm_panels
      + self.fans
      + self.vacuums
      + self.calendars
      + list(self.scene_map.values())
    )
    self._refresh_vacuum_companions()
    if self._runtime_setup_complete and tuple(self._state_watch_entities()) != previous_tracked:
      self._resubscribe_state_events()

    if self._runtime_setup_complete:
      self._sync_weather_subscriptions()
    # A picture subscribed before the panel's declaration (a new choice)
    # is sent now; one no longer served stops (images.py). Only once this
    # entry is set up: before, its panel would seem served nothing.
    domain_data = self.hass.data.get(DOMAIN, {})
    images = domain_data.get(DATA_IMAGES)
    if images is not None and domain_data.get("entries", {}).get(self.entry.entry_id) is self:
      images.recheck()

  def _state_watch_entities(self) -> List[str]:
    """Tracked entities plus the sensors a Vacuum tile shows beside its vacuum."""
    return _unique_entities(list(self.tracked_entities) + list(getattr(self, "_vacuum_of_companion", {})))

  def _resubscribe_state_events(self) -> None:
    if self._unsub_state:
      self._unsub_state()
      self._unsub_state = None
    watched = self._state_watch_entities()
    if watched:
      self._unsub_state = async_track_state_change_event(self.hass, watched, self._handle_state_event)

  def _refresh_vacuum_companions(self) -> None:
    """Find each vacuum's battery, cleaned area, cleaning time and map
    entities on its own device (vacuum_helpers.pick_companions)."""
    registry = er.async_get(self.hass)
    companions: Dict[str, Dict[str, Optional[str]]] = {}
    for vacuum in getattr(self, "vacuums", []):
      entry = registry.async_get(vacuum)
      rows: List[Dict[str, Any]] = []
      if entry is not None and entry.device_id:
        for item in er.async_entries_for_device(registry, entry.device_id):
          if item.entity_id == vacuum:
            continue
          state = self.hass.states.get(item.entity_id)
          attributes = state.attributes if state is not None else {}
          rows.append({
            "entity_id": item.entity_id,
            "device_class": attributes.get("device_class") or item.device_class or item.original_device_class,
            "unit": attributes.get("unit_of_measurement") or item.unit_of_measurement,
            "state_class": attributes.get("state_class"),
          })
      companions[vacuum] = pick_companions(rows)
    self._vacuum_companions = companions
    self._vacuum_of_companion = {
      companion: vacuum
      for vacuum, picked in companions.items()
      for key, companion in picked.items()
      if companion and key != "map"
    }
    maps = _unique_entities([picked["map"] for picked in companions.values() if picked.get("map")])
    changed = maps != self.vacuum_maps
    self.vacuum_maps = maps
    if changed and self._runtime_setup_complete:
      images = self.hass.data.get(DOMAIN, {}).get(DATA_IMAGES)
      if images is not None:
        images.recheck()

  def _vacuum_areas(self, entity_id: str) -> List[Dict[str, str]]:
    """The areas a vacuum can clean: its registry option area_mapping
    (Home Assistant's vacuum.clean_area), named by the area registry."""
    entry = er.async_get(self.hass).async_get(entity_id)
    options = (entry.options or {}).get(VACUUM_DOMAIN, {}) if entry is not None else {}
    mapping = options.get("area_mapping") if isinstance(options, dict) else None
    if not isinstance(mapping, dict):
      return []
    registry = ar.async_get(self.hass)
    names: Dict[str, str] = {}
    for area_id in mapping:
      area = registry.async_get_area(area_id) if isinstance(area_id, str) else None
      if area is not None:
        names[area_id] = area.name
    return area_choices(mapping, names)

  def _vacuum_extras(self, entity_id: str) -> Dict[str, Any]:
    picked = self._vacuum_companions.get(entity_id, {})

    def state_of(key: str) -> Optional[State]:
      companion = picked.get(key)
      return self.hass.states.get(companion) if companion else None

    battery = state_of("battery")
    area = state_of("cleaned_area")
    duration = state_of("cleaning_time")
    return {
      "battery": battery_level(battery.state) if battery is not None else None,
      "cleaned_area": area_measure(area.state, area.attributes.get("unit_of_measurement")) if area is not None else None,
      "cleaning_time": (
        time_measure(duration.state, duration.attributes.get("unit_of_measurement")) if duration is not None else None
      ),
      "map": picked.get("map"),
      "areas": self._vacuum_areas(entity_id),
    }

  @callback
  def _handle_vacuum_registry_event(self, event) -> None:
    """A new area mapping, or entities added to or removed from a device."""
    if not getattr(self, "vacuums", []):
      return
    if event.data.get("entity_id") not in self.vacuums and event.data.get("action") not in ("create", "remove"):
      return
    if self._vacuum_refresh_cancel is not None:
      self._vacuum_refresh_cancel()

    @callback
    def _refresh(_now) -> None:
      self._vacuum_refresh_cancel = None
      previous = tuple(self._state_watch_entities())
      self._refresh_vacuum_companions()
      if tuple(self._state_watch_entities()) != previous:
        self._resubscribe_state_events()
      for vacuum in self.vacuums:
        self.hass.async_create_task(self._async_publish_detail_state(vacuum, self.hass.states.get(vacuum)))

    self._vacuum_refresh_cancel = async_call_later(self.hass, 2, _refresh)

  async def async_setup(self) -> None:
    """Subscribe to MQTT topics and start observers."""
    await self._async_load_panel_entities()
    self._refresh_runtime_entity_lists()
    self._unsub_connected = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/stat/connected",
      self._async_handle_connected,
    )
    self._unsub_ip = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/stat/ip",
      self._async_handle_ip,
    )
    self._unsub_secure_status = await mqtt.async_subscribe(
      self.hass,
      command_status_topic(self.base_topic),
      self._async_handle_secure_status,
    )
    # Every panel may ask to pair; firmware without pairing never does.
    self._unsub_pair = await mqtt.async_subscribe(
      self.hass,
      self._pairing.panel_topic,
      self._async_handle_pair_message,
    )
    self._schedule_pairing_tick()
    # The Audio page's speakers and the sounds they play (sound_targets.py);
    # firmware without the page never sends here.
    async_register_sound_views(self.hass)
    await self._async_load_sound_request()
    self._unsub_sound = await mqtt.async_subscribe(
      self.hass,
      sound_status_topic(self.base_topic),
      self._async_handle_sound_request,
      qos=0,
    )
    # Home Assistant's timers on a panel without a microphone (the ESP32-S3
    # boards, user 2026-12-12): the satellite passes them on elsewhere.
    capabilities = merged_capabilities_data(self.entry)
    if supports(capabilities, "timers") and not supports(capabilities, "audio_input"):
      device = dr.async_get(self.hass).async_get_or_create(
        config_entry_id=self.entry.entry_id, **entry_device_fields(self.entry))
      self._timer_host = PanelTimerHost(self.hass, self.entry, self.base_topic, device.id)
      await self._timer_host.async_start()
    channel = self._command_channel
    if channel is not None:
      await self._async_setup_secure_commands()
    # While the pairing is being removed, plain commands work again.
    if channel is None or channel.removing:
      await self._async_setup_plain_commands()

    self._resubscribe_state_events()
    self._unsub_vacuum_registry = self.hass.bus.async_listen(
      er.EVENT_ENTITY_REGISTRY_UPDATED, self._handle_vacuum_registry_event,
    )
    self._runtime_setup_complete = True
    await self._async_setup_requests()
    if dashboard_reachable(self.entry):
      self.dashboard_remote = PanelRemote(self.hass, self.entry, self, self.base_topic)
      await self.dashboard_remote.async_start()

  async def _async_setup_plain_commands(self) -> None:
    """Subscribe the unencrypted command topics of an unpaired panel."""
    self._unsub_scene = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/scene",
      self._async_handle_scene_command,
    )

    self._unsub_light = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/light",
      self._async_handle_light_command,
    )

    self._unsub_switch = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/switch",
      self._async_handle_switch_command,
    )

    self._unsub_value = await mqtt.async_subscribe(
      self.hass, f"{self.base_topic}/cmnd/value", self._async_handle_value_command,
    )
    self._unsub_media = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/media",
      self._async_handle_media_command,
    )

    self._unsub_climate = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/climate",
      self._async_handle_climate_command,
    )

    self._unsub_cover = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/cover",
      self._async_handle_cover_command,
    )

    self._unsub_camera = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/camera",
      self._async_handle_camera_command,
    )

    self._unsub_fan = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/fan",
      self._async_handle_fan_command,
    )
    self._unsub_vacuum = await mqtt.async_subscribe(
      self.hass,
      f"{self.base_topic}/cmnd/vacuum",
      self._async_handle_vacuum_command,
    )
    # Lock and Alarm commands have no plain topic: they are accepted only
    # sealed from a paired panel (_command_handlers, _access_secured).

  async def _async_setup_secure_commands(self) -> None:
    """A paired panel sends its commands only sealed on {base}/secure/panel.

    The plain command topics stay unsubscribed, so a forged unencrypted
    command is never executed. The rekey asks the panel for a new session,
    because a restarted Bridge no longer knows the previous one. While the
    pairing is being removed, the session only carries the unpair.
    """
    channel = self._command_channel
    self._unsub_secure = await mqtt.async_subscribe(
      self.hass,
      channel.panel_topic,
      self._async_handle_secure_panel_message,
    )
    self._unsub_start_rekey = async_call_later(
      self.hass, SECURE_START_REKEY_DELAY_S, self._async_send_start_rekey,
    )
    if channel.removing:
      _LOGGER.info(
        "HomeTiles encryption of %s turned off; waiting for the panel to turn it off too (key id %s)",
        self.base_topic, channel.keys.key_id,
      )
      return
    _LOGGER.info(
      "HomeTiles encrypted commands enabled for %s (key id %s)",
      self.base_topic, channel.keys.key_id,
    )

  async def _async_setup_requests(self) -> None:
    """Prime the icon cache and subscribe the panel's request topics."""
    self._prime_icon_cache()

    _LOGGER.info(
      "Tab5 MQTT bridge ready (device=%s, base=%s, ha_prefix=%s, sensors=%d, lights=%d, switches=%d, media=%d, climate=%d, covers=%d, cameras=%d, locks=%d, alarm panels=%d, fans=%d)",
      self.device_id or "n/a",
      self.base_topic,
      self.ha_prefix,
      len(self.sensors),
      len(self.lights),
      len(self.switches),
      len(self.media_players),
      len(self.climates),
      len(self.covers),
      len(self.cameras),
      len(self.locks),
      len(self.alarm_panels),
      len(self.fans),
    )
    if self.config_topic:
      request_topic = f"{CONFIG_TOPIC_ROOT}/{self.device_id}/bridge/request"
      self._unsub_request = await mqtt.async_subscribe(
        self.hass,
        request_topic,
        self._async_on_refresh_request,
      )
      _LOGGER.debug("Tab5 subscribed to request topic %s", request_topic)
    if self.history_request_topic:
      self._unsub_history = await mqtt.async_subscribe(
        self.hass,
        self.history_request_topic,
        self._async_on_history_request,
      )
      _LOGGER.debug("Tab5 subscribed to history topic %s", self.history_request_topic)
    if self.weather_request_topic:
      self._unsub_weather = await mqtt.async_subscribe(
        self.hass,
        self.weather_request_topic,
        self._async_on_weather_request,
      )
      _LOGGER.debug("Tab5 subscribed to weather topic %s", self.weather_request_topic)
    if self.energy_request_topic:
      self._unsub_energy = await mqtt.async_subscribe(
        self.hass,
        self.energy_request_topic,
        self._async_on_energy_request,
      )
      _LOGGER.debug("Tab5 subscribed to energy topic %s", self.energy_request_topic)
    if self.time_request_topic:
      self._unsub_time = await mqtt.async_subscribe(
        self.hass,
        self.time_request_topic,
        self._async_on_time_request,
      )
    self._schedule_config_refresh()
    self._unsub_weather_stop = self.hass.bus.async_listen_once(
      EVENT_HOMEASSISTANT_STOP, self._async_stop_weather_updates
    )
    self._unsub_weather_started = async_at_started(self.hass, self._weather_started)

  async def async_unload(self) -> None:
    """Cleanup subscriptions."""
    self._runtime_setup_complete = False
    if self.dashboard_remote is not None:
      await self.dashboard_remote.async_stop()
    await self._async_stop_weather_updates()
    self._stop_calendar_updates()
    # Release any state-publish ownership so a surviving entry can reclaim it.
    owners = self.hass.data.get(DOMAIN, {}).get("state_owners")
    if owners:
      for key in [k for k, v in owners.items() if v == self.entry.entry_id]:
        owners.pop(key, None)
    if self._unsub_state:
      self._unsub_state()
      self._unsub_state = None
    if self._unsub_connected:
      self._unsub_connected()
      self._unsub_connected = None
    if self._unsub_ip:
      self._unsub_ip()
      self._unsub_ip = None
    if self._unsub_scene:
      self._unsub_scene()
      self._unsub_scene = None
    if self._unsub_light:
      self._unsub_light()
      self._unsub_light = None
    if self._unsub_switch:
      self._unsub_switch()
      self._unsub_switch = None
    if self._unsub_value:
      self._unsub_value()
      self._unsub_value = None
    if self._unsub_media:
      self._unsub_media()
      self._unsub_media = None
    if self._unsub_climate:
      self._unsub_climate()
      self._unsub_climate = None
    if self._unsub_cover:
      self._unsub_cover()
      self._unsub_cover = None
    if self._unsub_camera:
      self._unsub_camera()
      self._unsub_camera = None
    if self._unsub_fan:
      self._unsub_fan()
      self._unsub_fan = None
    if self._unsub_vacuum:
      self._unsub_vacuum()
      self._unsub_vacuum = None
    if self._unsub_vacuum_registry:
      self._unsub_vacuum_registry()
      self._unsub_vacuum_registry = None
    if self._vacuum_refresh_cancel is not None:
      self._vacuum_refresh_cancel()
      self._vacuum_refresh_cancel = None
    if self._unsub_start_rekey:
      self._unsub_start_rekey()
      self._unsub_start_rekey = None
    if self._unsub_pair:
      self._unsub_pair()
      self._unsub_pair = None
    if self._unsub_sound:
      self._unsub_sound()
      self._unsub_sound = None
    # Lowered music goes back before the entry goes.
    await self._async_restore_all_speakers()
    if self._timer_host is not None:
      await self._timer_host.async_stop()
      self._timer_host = None
    if self._unsub_pairing_tick:
      self._unsub_pairing_tick()
      self._unsub_pairing_tick = None
    if self._unsub_secure:
      self._unsub_secure()
      self._unsub_secure = None
    if self._unsub_secure_status:
      self._unsub_secure_status()
      self._unsub_secure_status = None
    camera_stream_manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if camera_stream_manager and self.device_id:
      await camera_stream_manager.async_stop_device(self.device_id)
    if hasattr(self, "_unsub_request") and self._unsub_request:
      self._unsub_request()
      self._unsub_request = None
    if self._unsub_history:
      self._unsub_history()
      self._unsub_history = None
    if self._unsub_weather:
      self._unsub_weather()
      self._unsub_weather = None
    if self._unsub_energy:
      self._unsub_energy()
      self._unsub_energy = None
    if self._unsub_time:
      self._unsub_time()
      self._unsub_time = None
    if self._config_refresh_handles:
      for unsub in self._config_refresh_handles:
        unsub()
      self._config_refresh_handles = []
      self._config_refresh_pending = 0
    if self._icon_refresh_handle:
      self._icon_refresh_handle()
      self._icon_refresh_handle = None
    for unsub in getattr(self, "_media_artwork_timers", {}).values():
      unsub()
    self._media_artwork_timers = {}

  async def async_publish_config_to_device(self, *, force: bool = False) -> None:
    """Publish retained config when its stable metadata changed.

    Startup retries still rebuild the payload so entities registered a little
    later are picked up. Runtime values, states and icons are delivered through
    their lightweight topics and do not invalidate the config signature. An
    explicit firmware request can force a full resend when needed.
    """
    if not self.config_topic or not self.device_id:
      return
    async with self._config_publish_lock:
      self._refresh_runtime_entity_lists()
      await entity_icons.async_load_entity_icons(self.hass, self.tracked_entities)
      # Every wait comes before the entities' values are read: from here to
      # the publish nothing pauses, so a state published meanwhile never
      # reaches the panel before an older value of this configuration, which
      # the panel would keep (a temperature tile kept a superseded value for
      # days while the configuration waited for the Energy dashboard).
      energy_cats = self._energy_categories()
      energy_entries = await self._build_energy_meta(energy_cats) if energy_cats else []
      config_data: dict[str, Any] = {
          "device_id": self.device_id,
          "base_topic": self.base_topic,
          "ha_prefix": self.ha_prefix,
          # Home Assistant's time zone for a panel set to take it from here
          # (near the start: a panel can only cut a long configuration's end).
          "time_zone_rule": posix_rule(dt_util.now()),
          "sensors": self.sensors,
          "configured_sensors": self._configured_sensors,
          "sensor_meta": self._build_sensor_meta(),
          CONF_BINARY_SENSORS: self.binary_sensors,
          "binary_sensor_meta": self._build_binary_sensor_meta(),
          CONF_WEATHERS: self.weathers,
          "weather_meta": self._build_weather_meta(),
          "lights": self.lights,
          "light_meta": self._build_entity_meta(self.lights),
          "switches": self.switches,
          "switch_meta": self._build_entity_meta(self.switches),
          CONF_MEDIA_PLAYERS: self.media_players,
          "media_player_meta": self._build_entity_meta(self.media_players),
          CONF_CLIMATES: self.climates,
          "climate_meta": self._build_entity_meta(self.climates),
          CONF_NUMBERS: self.numbers,
          CONF_SELECTS: self.selects,
          CONF_DATETIMES: self.datetimes,
          CONF_COVERS: self.covers,
          "cover_meta": self._build_entity_meta(self.covers),
          "editable_meta": self._build_entity_meta(self.numbers + self.selects + self.datetimes),
          CONF_CAMERAS: self.cameras,
          "camera_meta": self._build_entity_meta(self.cameras),
          CONF_IMAGES: self.images,
          "image_meta": self._build_entity_meta(self.images),
          CONF_LOCKS: self.locks,
          "lock_meta": self._build_entity_meta(self.locks),
          CONF_ALARM_PANELS: self.alarm_panels,
          "alarm_panel_meta": self._build_entity_meta(self.alarm_panels),
          CONF_FANS: self.fans,
          "fan_meta": self._build_entity_meta(self.fans),
          CONF_VACUUMS: self.vacuums,
          "vacuum_meta": self._build_entity_meta(self.vacuums),
          CONF_CALENDARS: self.calendars,
          "calendar_meta": self._build_entity_meta(self.calendars),
          "scene_meta": self._build_scene_meta(),
          "scene_map": self.scene_map,
          # The picker searches through this Bridge, and the panel declares
          # its tiles' entities (entity_search.py): 2 = declarations, 3 = also
          # the Energy dashboard's sources (entity_search.ENERGY_LIST), 4 =
          # also scenes, scripts and buttons for the Scene tile, 5 = also
          # calendars and their retained `events` topic (Calendar tile), 6 =
          # also vacuums and their `detail` topic (Vacuum tile).
          # 7: the radar's places and the Bridge's own cameras; 8: the lists
          # searched only ("icon_sources", "any"); 9: the View select takes
          # the panel's "screensaver" target (#176).
          "entity_search": 9,
          # A Camera tile may ask for its camera's video (tile_video.py). A
          # flag of its own: panels up to v0.9.11 read one digit of the level
          # above.
          "tile_video": 1,
          # The picker also searches the list of the standby clocks
          # (entity_search.SEARCH_ONLY_DOMAINS "standby"). A flag of its own
          # for the same reason.
          "standby_search": 1,
          # This Bridge sends name, unit and icon changes by itself
          # (_handle_state_event), so a panel that reads this flag needs no
          # refresh every minute, only after a reconnect or a lost message.
          "push": 1,
      }
      if energy_entries:
        config_data["energy"] = energy_entries
      # What this configuration says about each entity; _handle_state_event()
      # republishes it when a later state differs.
      for entity_id in self.tracked_entities:
        state = self.hass.states.get(entity_id)
        if state is not None:
          self._config_meta_cache[entity_id] = _config_meta_key(state)
      signature = _config_signature(config_data)
      if not force and signature == self._last_config_signature:
        _LOGGER.debug(
          "Tab5 config unchanged; skipping duplicate publish to %s",
          self.config_topic,
        )
        return
      payload = json.dumps(config_data)
      _LOGGER.debug(
        "Publishing Tab5 config to %s (%d bytes, forced=%s)",
        self.config_topic,
        len(payload),
        force,
      )
      await mqtt.async_publish(
        self.hass,
        self.config_topic,
        payload,
        qos=1,
        retain=True,
      )
      self._last_config_signature = signature
      await self._async_publish_icon_update()

  async def async_publish_snapshot(self, entity_ids: Optional[Iterable[str]] = None) -> None:
    """Push all configured entities (or only `entity_ids`) to MQTT."""
    # Lock, Alarm and Fan tiles also read the additive detail topic.
    detail_entities = self._detail_entities()
    for entity_id in (self.tracked_entities if entity_ids is None else list(entity_ids)):
      state = self.hass.states.get(entity_id)
      if entity_id in getattr(self, "numbers", []) + getattr(self, "selects", []) + getattr(self, "datetimes", []) and not state:
        await self._async_publish_editable_state(entity_id, None)
      if not state:
        if entity_id in self.binary_sensors:
          await self._async_publish_binary_sensor_absent_state(entity_id)
        elif entity_id in self.switches:
          await self._async_publish_switch_absent_state(entity_id)
        if entity_id in detail_entities:
          await self._async_publish_detail_state(entity_id, None)
        continue
      await self._async_publish_entity_state(entity_id, state)
    calendars = getattr(self, "calendars", [])
    targets = calendars if entity_ids is None else [e for e in entity_ids if e in calendars]
    if targets:
      self._schedule_calendar_refresh(targets)

  def _editable_payload(self, entity_id, state):
    payload = build_editable_payload(
      entity_id, state.state if state else None,
      state.attributes if state else {}, self._editable_session,
      self.hass.config.time_zone,
    )
    changed = getattr(state, "last_changed", None)
    if isinstance(changed, datetime):
      payload["last_changed"] = int(changed.timestamp())
    return payload

  async def _async_publish_editable_state(self, entity_id, state):
    if not self._owns_state_publish(entity_id):
      return
    payload = json.dumps(self._editable_payload(entity_id, state), ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_CONTROL_BYTES:
      return
    # An additive topic preserves plain state payloads consumed by old firmware.
    await mqtt.async_publish(self.hass, self._ha_topic_for_entity(entity_id, "control"),
                             payload, qos=0, retain=True)

  def _has_default_code(self, entity_id: str, attributes: Any) -> bool:
    """Whether Home Assistant would fill in a usable default code.

    The default code is only compared here; it is never logged or sent.
    """
    registry_entry = er.async_get(self.hass).async_get(entity_id)
    options = getattr(registry_entry, "options", None) or {}
    domain = entity_domain(entity_id)
    domain_options = options.get(domain) or {}
    return default_code_usable(
      domain, (attributes or {}).get("code_format"), domain_options.get("default_code"),
    )

  def _code_guard(self) -> CodeGuard:
    """This panel's code guard; kept in hass.data so an entry reload cannot reset it."""
    guards = self.hass.data.setdefault(DOMAIN, {}).setdefault("_code_guards", {})
    guard = guards.get(self.entry.entry_id)
    if guard is None:
      guard = guards[self.entry.entry_id] = CodeGuard(monotonic)
    return guard

  def _detail_entities(self) -> List[str]:
    """Lock, Alarm, Fan and Vacuum tiles read the additive detail topic."""
    return (getattr(self, "locks", []) + getattr(self, "alarm_panels", []) + getattr(self, "fans", [])
            + getattr(self, "vacuums", []))

  def _detail_payload(self, entity_id: str, state: Optional[State]) -> Dict[str, Any]:
    domain = entity_domain(entity_id)
    value = state.state if state is not None else None
    attributes = state.attributes if state is not None else {}
    if domain == FAN_DOMAIN:
      return build_fan_detail(value, attributes)
    if domain == VACUUM_DOMAIN:
      return build_vacuum_detail(value, attributes, self._vacuum_extras(entity_id))
    return build_access_detail(
      domain, value, attributes,
      has_default_code=self._has_default_code(entity_id, attributes),
      allowed_without_code=entity_id in self.open_without_code,
    )

  async def _async_publish_detail_state(self, entity_id: str, state: Optional[State]) -> None:
    """Lock, Alarm and Fan tile state on the additive retained detail topic.

    The plain state topic keeps its established format for older firmware and
    other tile types showing the same entity.
    """
    if not self._owns_state_publish(entity_id):
      return
    payload = json.dumps(
      self._detail_payload(entity_id, state), ensure_ascii=False, separators=(",", ":"),
    )
    await mqtt.async_publish(
      self.hass, self._ha_topic_for_entity(entity_id, "detail"), payload, qos=0, retain=True,
    )

  @callback
  def _schedule_calendar_refresh(self, entity_ids: Iterable[str]) -> None:
    """Fetch and publish the events of `entity_ids` shortly (coalesced)."""
    if not self._runtime_setup_complete:
      return
    self._calendar_pending.update(e for e in entity_ids if e in self.calendars)
    if self._calendar_pending and self._unsub_calendar_interval is None:
      # Started with the first calendar: edits of future events do not change
      # the state, and the window moves at midnight.
      self._unsub_calendar_interval = async_track_time_interval(
        self.hass, self._calendar_interval_tick, timedelta(seconds=CALENDAR_REFRESH_S)
      )
    if not self._calendar_pending or self._calendar_refresh_handle is not None:
      return

    @callback
    def _due(_now) -> None:
      self._calendar_refresh_handle = None
      if self._calendar_task is None:
        self._calendar_task = self.hass.async_create_task(self._async_process_calendar_updates())

    self._calendar_refresh_handle = async_call_later(self.hass, calendar_events.DEBOUNCE_S, _due)

  @callback
  def _calendar_interval_tick(self, _now=None) -> None:
    self._schedule_calendar_refresh(self.calendars)

  async def _async_process_calendar_updates(self) -> None:
    try:
      while self._runtime_setup_complete and self._calendar_pending:
        entity_id = self._calendar_pending.pop()
        try:
          await self._async_publish_calendar_events(entity_id)
        except Exception:
          _LOGGER.debug("Tab5 calendar update failed for %s", entity_id, exc_info=True)
    finally:
      self._calendar_task = None

  async def _async_publish_calendar_events(self, entity_id: str) -> None:
    """The Calendar tile's events of one calendar on its retained `events` topic."""
    if entity_id not in self.calendars or entity_domain(entity_id) != CALENDAR_DOMAIN:
      return
    if not self._owns_state_publish(entity_id):
      return
    start, end = calendar_events.fetch_window(dt_util.now().date())
    state = self.hass.states.get(entity_id)
    if state is None or state.state == "unavailable":
      payload = calendar_events.unavailable_payload(start, end)
    else:
      zone = getattr(dt_util, "get_default_time_zone", lambda: dt_util.DEFAULT_TIME_ZONE)()
      begin = datetime.combine(start, datetime.min.time(), tzinfo=zone)
      finish = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=zone)
      try:
        response = await self.hass.services.async_call(
          CALENDAR_DOMAIN, "get_events",
          {"entity_id": entity_id, "start_date_time": begin.isoformat(), "end_date_time": finish.isoformat()},
          blocking=True, return_response=True,
        )
      except Exception as err:
        # Keep the last retained events rather than publishing an empty list.
        _LOGGER.debug("Tab5 calendar.get_events failed for %s (%s)", entity_id, err)
        return
      events = calendar_events.events_of_response(response, entity_id)
      if events is None:
        return
      payload = calendar_events.build_payload(events, start, end, state.state, zone)
    if self._calendar_last_payload.get(entity_id) == payload:
      return
    self._calendar_last_payload[entity_id] = payload
    await mqtt.async_publish(
      self.hass, self._ha_topic_for_entity(entity_id, "events"), payload, qos=0, retain=True,
    )

  def _stop_calendar_updates(self) -> None:
    for name in ("_unsub_calendar_interval", "_calendar_refresh_handle"):
      unsubscribe = getattr(self, name, None)
      if unsubscribe is not None:
        unsubscribe()
        setattr(self, name, None)
    getattr(self, "_calendar_pending", set()).clear()
    task = getattr(self, "_calendar_task", None)
    if task is not None:
      task.cancel()
      self._calendar_task = None

  def _access_secured(self, msg: Any, command: Dict[str, Any]) -> bool:
    """Lock and Alarm need a sealed command from a paired panel with a Web Admin password.

    The panel states its password in the sealed command itself, so the claim
    is authenticated and fresh (a retained announcement could be stale).
    """
    channel = self._command_channel
    return (
      isinstance(msg, _OpenedCommand)
      and channel is not None
      and not channel.removing
      and command.get("web_auth") is True
    )

  async def _async_publish_access_result(
    self, leaf: str, entity_id: str, command_id: str, status: str, retry_after: int = 0,
  ) -> None:
    result: Dict[str, Any] = {"entity_id": entity_id, "id": command_id, "status": status}
    if retry_after > 0:
      result["retry_after"] = int(retry_after)
    await mqtt.async_publish(
      self.hass, f"{self.base_topic}/stat/{leaf}",
      json.dumps(result, separators=(",", ":")), qos=0, retain=False,
    )

  def _notify_code_lockout(self, entity_id: str, seconds: int) -> None:
    state = self.hass.states.get(entity_id)
    name = state.name if state is not None and state.name else entity_id
    wait = f"{seconds} seconds" if seconds < 120 else f"{round(seconds / 60)} minutes"
    persistent_notification.async_create(
      self.hass,
      f"Several wrong codes were entered for {name} on the display {self.entry.title}. "
      f"Code entry for it is blocked there for {wait}.",
      title="HomeTiles Bridge",
      notification_id=f"{DOMAIN}_{self.entry.entry_id}_code_{entity_id}",
    )

  async def _async_handle_lock_command(self, msg: Any) -> None:
    await self._async_handle_access_command(LOCK_DOMAIN, msg)

  async def _async_handle_alarm_command(self, msg: Any) -> None:
    await self._async_handle_access_command(ALARM_DOMAIN, msg)

  async def _async_handle_access_command(self, domain: str, msg: Any) -> None:
    """Run a Lock or Alarm command and answer on {base}/stat/<leaf>.

    The payload may carry a code: it is never logged, stored or retained, and
    no log line below includes the payload.
    """
    if getattr(msg, "retain", False):
      return
    leaf = "lock" if domain == LOCK_DOMAIN else "alarm"
    now = dt_util.utcnow().timestamp()
    try:
      command = parse_access_command(msg.payload, now)
    except AnsweredAccessError as err:
      await self._async_publish_access_result(leaf, err.entity_id, err.command_id, err.status)
      return
    except AccessError:
      if self._secure_log_due(f"{leaf}_malformed"):
        _LOGGER.warning("HomeTiles %s command for %s ignored (malformed)", leaf, self.base_topic)
      return
    entity_id, command_id = command["entity_id"], command["id"]

    self._access_seen = {key: expiry for key, expiry in self._access_seen.items() if expiry > now}
    if command_id in self._access_seen or len(self._access_seen) >= ACCESS_SEEN_MAX:
      return
    self._access_seen[command_id] = now + ACCESS_COMMAND_WINDOW_S

    async def answer(status: str, retry_after: int = 0) -> None:
      await self._async_publish_access_result(leaf, entity_id, command_id, status, retry_after)

    if not self._access_secured(msg, command):
      if self._secure_log_due(f"{leaf}_not_secured"):
        _LOGGER.warning(
          "HomeTiles %s command for %s refused: the panel needs encryption and a Web Admin password",
          leaf, self.base_topic,
        )
      await answer(STATUS_NOT_SECURED)
      return
    candidates = self.locks if domain == LOCK_DOMAIN else self.alarm_panels
    if entity_id not in candidates or entity_domain(entity_id) != domain:
      await answer(STATUS_NOT_ALLOWED)
      return

    state = self.hass.states.get(entity_id)
    attributes = state.attributes if state is not None else {}
    guard = self._code_guard()
    try:
      service, service_data = plan_access_call(
        domain, command,
        state.state if state is not None else None,
        attributes,
        has_default_code=self._has_default_code(entity_id, attributes),
        allowed_without_code=entity_id in self.open_without_code,
      )
    except AccessError as err:
      blocked = guard.retry_after(entity_id)
      if err.status == STATUS_CODE_REQUIRED and blocked:
        await answer(STATUS_LOCKED_OUT, blocked)
      else:
        await answer(err.status)
      return
    # Only commands carrying a code pass the guard: one at a time, at most
    # ten per minute, and none while wrong codes keep it locked.
    with_code = "code" in service_data

    def lockout_started(seconds: int) -> None:
      if not seconds:
        return
      _LOGGER.warning(
        "HomeTiles code entry for %s on %s blocked for %d s after repeated wrong codes",
        entity_id, self.base_topic, seconds,
      )
      self._notify_code_lockout(entity_id, seconds)

    if with_code:
      refused, blocked = guard.admit(entity_id)
      if refused:
        await answer(refused, blocked)
        return
      # A device with codes in the Bridge options gets only those: many
      # devices ignore a wrong code without an error, Home Assistant answers
      # ok, and neither "wrong code" nor the lockout could reach the panel.
      known = self.access_codes.get(entity_id)
      if known and not access_code_matches(service_data.get("code"), known):
        service_data = {}
        lockout_started(guard.finish(entity_id, STATUS_WRONG_CODE))
        _LOGGER.debug("HomeTiles %s %s for %s: wrong code (Bridge)", leaf, command["action"], entity_id)
        await answer(STATUS_WRONG_CODE, guard.retry_after(entity_id))
        return

    def outcome(task: asyncio.Future) -> str:
      if task.cancelled():
        return STATUS_FAILED
      error = task.exception()
      return STATUS_OK if error is None else classify_service_error(error)

    def finished(task: asyncio.Future) -> None:
      # Runs once per call, also after "pending" or a cancelled handler.
      status = outcome(task)
      if not with_code:
        return
      lockout_started(guard.finish(entity_id, status))

    task = self.hass.async_create_task(self._async_call_access_service(
      domain, service, {"entity_id": entity_id, **service_data}, entity_id,
    ))
    service_data = {}
    task.add_done_callback(finished)
    done, _pending = await asyncio.wait({task}, timeout=ACCESS_SERVICE_TIMEOUT_S)
    if not done:
      status = STATUS_PENDING
    else:
      status = outcome(task)
      if status == STATUS_FAILED:
        # Only the exception type: HA messages may quote the command.
        _LOGGER.warning(
          "HomeTiles %s %s for %s failed (%s)", leaf, command["action"], entity_id,
          "cancelled" if task.cancelled() else type(task.exception()).__name__,
        )
    retry_after = guard.retry_after(entity_id) if status == STATUS_WRONG_CODE else 0
    _LOGGER.debug("HomeTiles %s %s for %s: %s", leaf, command["action"], entity_id, status)
    await answer(status, retry_after)

  async def _async_call_access_service(
    self, domain: str, service: str, data: Dict[str, Any], entity_id: str,
  ) -> None:
    """Run a Lock or Alarm service; for an Alarmo panel also wait for its verdict.

    Alarmo reports a wrong code with an event instead of an error, right
    after its service returns; without waiting for it the panel saw ok and
    neither "wrong code" nor the lockout. Other integrations are unchanged.
    """
    registry_entry = er.async_get(self.hass).async_get(entity_id)
    if getattr(registry_entry, "platform", None) != ALARMO_PLATFORM:
      await self.hass.services.async_call(domain, service, data, blocking=True)
      return
    verdict: asyncio.Future = asyncio.get_running_loop().create_future()

    @callback
    def heard(event: Any) -> None:
      event_data = event.data or {}
      if verdict.done() or event_data.get("entity_id") != entity_id:
        return
      verdict.set_result(
        "success" if event.event_type == ALARMO_EVENT_SUCCESS else str(event_data.get("reason") or "")
      )

    unsubscribes = [
      self.hass.bus.async_listen(name, heard) for name in (ALARMO_EVENT_SUCCESS, ALARMO_EVENT_FAILED)
    ]
    try:
      await self.hass.services.async_call(domain, service, data, blocking=True)
      try:
        reason = await asyncio.wait_for(verdict, ALARMO_EVENT_WAIT_S)
      except asyncio.TimeoutError:
        return
    finally:
      for unsubscribe in unsubscribes:
        unsubscribe()
    if reason != "success":
      raise AlarmoRejected(reason)

  async def _async_handle_fan_command(self, msg: Any) -> None:
    """Execute Fan tile commands; only features the entity supports."""
    if getattr(msg, "retain", False):
      return
    command = parse_fan_command(msg.payload)
    if command is None:
      if self._secure_log_due("fan_malformed"):
        _LOGGER.warning("Unhandled fan command from HomeTiles (malformed)")
      return
    raw_entity = command.get("entity_id")
    entity_id = self._resolve_target_entity(
      str(raw_entity).strip() if raw_entity is not None else None, self.fans,
    )
    if not entity_id or entity_domain(entity_id) != FAN_DOMAIN:
      _LOGGER.warning("Unhandled fan command from HomeTiles (unknown entity): %s", raw_entity)
      return
    state = self.hass.states.get(entity_id)
    call = build_fan_service_call(
      command,
      state.state if state is not None else None,
      state.attributes if state is not None else {},
    )
    if call is None:
      _LOGGER.debug("Ignoring unsupported or unavailable HomeTiles fan command for %s", entity_id)
      return
    service, service_data = call
    await self.hass.services.async_call(
      FAN_DOMAIN, service, {"entity_id": entity_id, **service_data}, blocking=False,
    )

  async def _async_handle_vacuum_command(self, msg: Any) -> None:
    """Execute Vacuum tile commands; only features the entity supports."""
    if getattr(msg, "retain", False):
      return
    command = parse_vacuum_command(msg.payload)
    if command is None:
      if self._secure_log_due("vacuum_malformed"):
        _LOGGER.warning("Unhandled vacuum command from HomeTiles (malformed)")
      return
    raw_entity = command.get("entity_id")
    entity_id = self._resolve_target_entity(
      str(raw_entity).strip() if raw_entity is not None else None, self.vacuums,
    )
    if not entity_id or entity_domain(entity_id) != VACUUM_DOMAIN:
      _LOGGER.warning("Unhandled vacuum command from HomeTiles (unknown entity): %s", raw_entity)
      return
    state = self.hass.states.get(entity_id)
    call = build_vacuum_service_call(
      command,
      state.state if state is not None else None,
      state.attributes if state is not None else {},
      [area["id"] for area in self._vacuum_areas(entity_id)],
    )
    if call is None:
      _LOGGER.debug("Ignoring unsupported or unavailable HomeTiles vacuum command for %s", entity_id)
      return
    service, service_data = call
    await self.hass.services.async_call(
      VACUUM_DOMAIN, service, {"entity_id": entity_id, **service_data}, blocking=False,
    )

  async def _async_handle_value_command(self, msg):
    if getattr(msg, "retain", False) or len(msg.payload) > 2048:
      return
    command = _try_parse_json(msg.payload)
    if not isinstance(command, dict):
      return
    entity_id = command.get("entity_id")
    command_id = command.get("id")
    if (entity_id not in self.numbers + self.selects + self.datetimes or
        not isinstance(command_id, str) or not 1 <= len(command_id) <= 48):
      return
    now = dt_util.utcnow().timestamp()
    deadline = command.get("deadline")
    status = "invalid_value"
    try:
      if (isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or
          not 0 < deadline - now <= 15 or command.get("session") != self._editable_session):
        raise ValueError("expired")
      self._editable_seen = {key: expiry for key, expiry in self._editable_seen.items() if expiry > now}
      if command_id in self._editable_seen or len(self._editable_seen) >= 128:
        return
      self._editable_seen[command_id] = deadline
      state = self.hass.states.get(entity_id)
      payload = self._editable_payload(entity_id, state)
      if command.get("revision") != payload["revision"]:
        raise ValueError("changed")
      domain, service, data = build_editable_service_call(
        entity_id, command.get("value"), payload, self.hass.config.time_zone)
      await self.hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)
      status = "ok"
    except ValueError as error:
      status = str(error)
    except Exception:
      status = "failed"
      _LOGGER.exception("HomeTiles value command failed for %s", entity_id)
    await mqtt.async_publish(self.hass, f"{self.base_topic}/stat/value",
      json.dumps({"entity_id": entity_id, "id": command_id, "status": status}), qos=0, retain=False)
    await self._async_publish_editable_state(entity_id, self.hass.states.get(entity_id))

  async def _async_handle_editable_history(self, parsed):
    entity_id = parsed.get("entity_id")
    if entity_id not in self.numbers + self.selects + self.datetimes:
      return
    try:
      request = parse_state_history_request(parsed)
    except StateHistoryRequestError:
      return
    end = dt_util.utcnow()
    start = end - timedelta(hours=request.hours)
    current = self.hass.states.get(entity_id)
    available, complete, until = False, False, start
    states = []
    try:
      recorder = get_instance(self.hass)
      recorded = getattr(recorder, "entity_filter", None)
      available = bool(state_changes_during_period or get_last_state_changes)
      if callable(recorded):
        available = available and recorded(entity_id)
      if available:
        def fetch():
          return fetch_bounded_state_history(self.hass, entity_id, start, end,
            state_changes_during_period=state_changes_during_period,
            get_last_state_changes=get_last_state_changes,
            recent_limit=request.max_transitions + 1)
        states, complete, until = await recorder.async_add_executor_job(fetch)
    except Exception:
      available = False
      _LOGGER.debug("HomeTiles Recorder unavailable for %s", entity_id, exc_info=True)
    if domain_of(entity_id) in DATETIME_DOMAINS:
      normalized = []
      attributes = current.attributes if current else {}
      for record in states:
        raw = record.get("state") if isinstance(record, dict) else getattr(record, "state", None)
        changed = record.get("last_changed", record.get("last_updated")) if isinstance(record, dict) else getattr(record, "last_changed", None)
        value = build_editable_payload(entity_id, raw, attributes, self._editable_session, self.hass.config.time_zone)
        normalized.append({"state": value["state"], "last_changed": changed})
      states = normalized
      if current is not None:
        current = {"state": self._editable_payload(entity_id, current)["state"],
                   "last_changed": getattr(current, "last_changed", None)}
    response = build_state_history_response(entity_id, states, current, start, end,
      request.hours, request.max_transitions, history_available=available,
      history_complete=complete, history_complete_until=until)
    if domain_of(entity_id) in NUMBER_DOMAINS:
      response = add_number_history(response, states if available else [], start, end,
                                   288 if request.hours == 24 else 168,
                                   complete=complete, complete_until=until)
      response["unit"] = str((current.attributes if current else {}).get("unit_of_measurement") or "")[:32]
    response["request_id"] = str(parsed.get("request_id") or "")[:48]
    encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) <= STATE_HISTORY_MAX_RESPONSE_BYTES:
      await mqtt.async_publish(self.hass, self.history_response_topic, encoded, qos=0, retain=False)

  async def _async_publish_binary_sensor_absent_state(
    self, entity_id: str
  ) -> None:
    """Replace a stale retained binary state when HA has no current entity."""
    if entity_id not in self.binary_sensors or not self._owns_state_publish(entity_id):
      return
    await mqtt.async_publish(
      self.hass,
      self._ha_topic_for_entity(entity_id, "state"),
      json.dumps(
        build_binary_sensor_state_payload(None, {}, None),
        separators=(",", ":"),
      ),
      qos=0,
      retain=True,
    )

  async def _async_publish_switch_absent_state(self, entity_id: str) -> None:
    """Clear retained on/off state after removal, including during startup."""
    if entity_id not in self.switches or not self._owns_state_publish(entity_id):
      return
    await mqtt.async_publish(
      self.hass, self._ha_topic_for_entity(entity_id, "state"),
      ("unavailable" if entity_domain(entity_id) == "switch" else
       json.dumps(build_switch_state_payload(entity_id, None, {}))),
      qos=0, retain=True,
    )

  async def _async_build_state_payload(
    self,
    entity_id: str,
    state: State,
    *,
    include_media_cover: bool = True,
  ) -> str:
    if entity_id.startswith("media_player."):
      payload = _extract_media_player_payload(state, self.hass)
      self._add_media_group(entity_id, state, payload)
      self._gate_media_artwork(entity_id, payload)
      # Linked panels show the picture with this key (images.py).
      key = image_key_field(payload)
      if key is not None:
        payload["image_key"] = key
      if include_media_cover:
        await self._async_attach_media_cover_data(entity_id, payload)
      payload_text = json.dumps(payload, default=str)
      if include_media_cover:
        _LOGGER.debug(
          "Tab5 media state payload for %s: %s chars, cover_data=%s",
          entity_id,
          len(payload_text),
          "entity_picture_data" in payload,
        )
      return payload_text
    return self._build_state_payload(entity_id, state)

  def _gate_media_artwork(self, entity_id: str, payload: Dict[str, Any]) -> None:
    """Clear the panel cover only after the player stayed without artwork."""
    due_in = self._media_artwork_gate.apply(entity_id, payload, monotonic())
    if due_in is None:
      unsub = self._media_artwork_timers.pop(entity_id, None)
      if unsub:
        unsub()
      return
    if entity_id in self._media_artwork_timers:
      return

    @callback
    def _republish(_now) -> None:
      self._media_artwork_timers.pop(entity_id, None)
      state = self.hass.states.get(entity_id)
      if state is not None:
        self.hass.async_create_task(self._async_publish_entity_state(entity_id, state))

    # Without a new state change nothing would publish the cleared cover.
    self._media_artwork_timers[entity_id] = async_call_later(self.hass, due_in + 0.05, _republish)

  def _owns_state_publish(self, entity_id: str) -> bool:
    """Return True if this entry is responsible for publishing entity_id.

    Multiple config entries (devices) can track the same entities while
    sharing the same ha_prefix, which means they all resolve to the SAME
    global ``<ha_prefix>/<entity>/state`` topic. Without coordination every
    state change is published once per device (e.g. 3x for three displays),
    tripling MQTT traffic and the per-update work on every display. We let
    the first entry that handles a given (ha_prefix, entity) own its
    publishes; the others skip. An owner keeps it only while it still
    watches the entity: every entry starts with every panel's releases, and a
    panel's declaration then narrows its entry, which stops watching the
    rest. Such an entry kept owning an entity nobody else would publish (a
    temperature tile kept its value until its panel reconnected). Ownership
    is also released on unload.
    """
    owners = self.hass.data[DOMAIN].setdefault("state_owners", {})
    key = (self.ha_prefix, entity_id)
    owner = owners.get(key)
    if owner is not None and owner != self.entry.entry_id:
      holder = self.hass.data[DOMAIN].get("entries", {}).get(owner)
      if holder is not None and entity_id in getattr(holder, "tracked_entities", ()):
        return False
    owners[key] = self.entry.entry_id
    return True

  async def _async_publish_entity_state(self, entity_id: str, state: State) -> None:
    if not self._owns_state_publish(entity_id):
      return
    topic = self._ha_topic_for_entity(entity_id, "state")
    if entity_id in self.numbers + self.selects + self.datetimes:
      await self._async_publish_editable_state(entity_id, state)
    if entity_id in self._detail_entities():
      await self._async_publish_detail_state(entity_id, state)

    if entity_id.startswith("media_player."):
      generation = self._media_publish_generation.get(entity_id, 0) + 1
      self._media_publish_generation[entity_id] = generation
      # Publish the small state on an additional topic first. Previously every
      # play/pause/volume change waited for cover fetch/resize and then travelled
      # as a 12-19 KB MQTT packet. New firmware subscribes to state_fast as well
      # as state. Older firmware remains on the unchanged, full retained state
      # topic, so its cover/update behaviour stays completely compatible.
      fast_payload = await self._async_build_state_payload(
        entity_id,
        state,
        include_media_cover=False,
      )
      fast_topic = self._ha_topic_for_entity(entity_id, "state_fast")
      await mqtt.async_publish(self.hass, fast_topic, fast_payload, qos=0, retain=True)

    payload = await self._async_build_state_payload(entity_id, state)
    if entity_id.startswith("media_player."):
      # State-change tasks run concurrently. A slow cover HTTP request from an
      # older event must never arrive after a newer play/pause/title state and
      # overwrite it on the retained topic.
      if self._media_publish_generation.get(entity_id) != generation:
        _LOGGER.debug("Skipping stale media payload for %s", entity_id)
        return
    await mqtt.async_publish(self.hass, topic, payload, qos=0, retain=True)
    if _is_weather_entity(entity_id):
      await self._async_publish_weather_state(entity_id, state, retain=True)

  def _log_media_cover_warning(
    self,
    entity_id: str,
    reason: str,
    message: str,
    *args: Any,
  ) -> None:
    """Rate-limit recurring media-cover problems by entity and reason."""
    now = monotonic()
    key = (entity_id, reason)
    last_logged = self._media_cover_warning_last.get(key)
    if last_logged is not None and now - last_logged < MEDIA_COVER_WARNING_INTERVAL_SECONDS:
      return

    self._media_cover_warning_last[key] = now
    if len(self._media_cover_warning_last) > MEDIA_COVER_WARNING_MAX_KEYS:
      oldest_key = min(
        self._media_cover_warning_last,
        key=self._media_cover_warning_last.get,
      )
      self._media_cover_warning_last.pop(oldest_key, None)
    _LOGGER.warning(message, *args)

  async def _async_download_media_cover(self, entity_id: str, url: str) -> Optional[Tuple[bytes, str]]:
    """The cover from its address and the reported MIME type; None after a
    failure, which is logged (rate-limited)."""
    try:
      session = async_get_clientsession(self.hass)
      async with session.get(url, timeout=MEDIA_COVER_FETCH_TIMEOUT_S) as response:
        if response.status != 200:
          self._log_media_cover_warning(
            entity_id,
            f"http_{response.status}",
            "Tab5 media cover fetch failed for %s: HTTP %s",
            entity_id,
            response.status,
          )
          return None
        content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        # Drain the response in chunks. A single read(N) on aiohttp
        # occasionally returns short when the server uses chunked transfer
        # encoding (HA media_player_proxy does this), which leaves the JPEG
        # truncated. Looping until EOF or the byte cap is reached avoids that.
        chunks: List[bytes] = []
        received = 0
        async for chunk in response.content.iter_chunked(16384):
          if not chunk:
            break
          chunks.append(chunk)
          received += len(chunk)
          if received > MEDIA_COVER_FETCH_MAX_BYTES:
            break
        data = b"".join(chunks)
    except Exception as err:  # pragma: no cover - network dependent
      self._log_media_cover_warning(
        entity_id,
        "network",
        "Tab5 media cover fetch failed for %s: %s",
        entity_id,
        type(err).__name__,
      )
      return None
    return data, content_type

  async def _async_attach_media_cover_data(self, entity_id: str, payload: Dict[str, Any]) -> None:
    url = ""
    # Prefer media_image_url first - it usually points at the upstream CDN
    # (e.g. Spotify scdn.co) which is more stable than HA's media_player_proxy.
    # The proxy occasionally serves truncated JPEGs which the display then
    # renders only partially.
    for key in ("media_image_url", "entity_picture"):
      value = payload.get(key)
      if isinstance(value, str) and value.startswith(("http://", "https://")):
        url = value
        break
    if not url:
      _LOGGER.debug("Tab5 media cover has no artwork URL for %s", entity_id)
      return

    _LOGGER.debug("Tab5 media cover fetch started for %s", entity_id)

    cached = self._media_cover_cache.get(url)
    if cached:
      payload.update(cached)
      _LOGGER.debug(
        "Tab5 media cover cache hit for %s: %s bytes",
        entity_id,
        cached.get("entity_picture_bytes"),
      )
      return

    entity = _media_player_entity(self.hass, entity_id) if is_ha_media_proxy(url) else None
    if entity is not None:
      # Home Assistant's own proxy: the picture comes from the player itself.
      data, content_type = await _async_media_player_image(entity, entity_id)
      content_type = content_type.split(";")[0].strip().lower()
    else:
      downloaded = await self._async_download_media_cover(entity_id, url)
      if downloaded is None:
        return
      data, content_type = downloaded

    if len(data) == 0:
      self._log_media_cover_warning(
        entity_id,
        "empty",
        "Tab5 media cover skipped for %s: empty response",
        entity_id,
      )
      return

    # Some upstreams (radio TuneIn covers, etc.) advertise
    # application/octet-stream or no content-type at all. Don't reject those;
    # sniff the magic bytes instead and assign the correct MIME so the display
    # picks the right decoder.
    if data[:3] == b"\xff\xd8\xff":
      sniffed_mime = "image/jpeg"
    elif _is_png_payload(data):
      sniffed_mime = "image/png"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
      sniffed_mime = "image/gif"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
      sniffed_mime = "image/webp"
    else:
      sniffed_mime = ""

    if not content_type or not content_type.startswith("image/"):
      if sniffed_mime:
        _LOGGER.debug(
          "Tab5 media cover: %s reported content-type=%s, sniffed %s",
          entity_id,
          content_type or "<none>",
          sniffed_mime,
        )
        content_type = sniffed_mime
      else:
        self._log_media_cover_warning(
          entity_id,
          "invalid_type",
          "Tab5 media cover skipped for %s: content-type=%s, magic=%s",
          entity_id,
          content_type or "<none>",
          data[:4].hex(),
        )
        return
    elif sniffed_mime and sniffed_mime != content_type:
      # Server lied about the type (e.g. claimed jpeg but body is png) - trust
      # the bytes since the display routes by MIME.
      content_type = sniffed_mime

    if len(data) > MEDIA_COVER_FETCH_MAX_BYTES:
      self._log_media_cover_warning(
        entity_id,
        "fetch_too_large",
        "Tab5 media cover skipped for %s: %s bytes > fetch limit %s",
        entity_id,
        len(data),
        MEDIA_COVER_FETCH_MAX_BYTES,
      )
      return

    should_convert = True

    if should_convert or len(data) > MEDIA_COVER_MAX_BYTES:
      resized = await self.hass.async_add_executor_job(_resize_media_cover, data)
      if not resized:
        # Fallback: if Pillow is missing or the resize crashes, still ship the
        # original payload as long as it fits the MQTT cover budget. Otherwise
        # we drop the cover (display has no way to scale it down on its own).
        if len(data) <= MEDIA_COVER_MAX_BYTES and (
          content_type.startswith("image/jpeg")
          or content_type.startswith("image/jpg")
          or content_type.startswith("image/png")
          or _is_png_payload(data)
          or data[:3] == b"\xff\xd8\xff"
        ):
          self._log_media_cover_warning(
            entity_id,
            "resize_fallback",
            "Tab5 media cover: resize failed for %s, sending original (%s bytes, %s)",
            entity_id,
            len(data),
            content_type or "unknown",
          )
        else:
          self._log_media_cover_warning(
            entity_id,
            "conversion_failed",
            "Tab5 media cover skipped for %s: %s bytes, type=%s, conversion failed",
            entity_id,
            len(data),
            content_type or "unknown",
          )
          return
      else:
        resized_data, resized_mime = resized
        _LOGGER.debug(
          "Tab5 media cover converted for %s: %s %s bytes -> %s %s bytes",
          entity_id,
          content_type or "unknown",
          len(data),
          resized_mime,
          len(resized_data),
        )
        data = resized_data
        content_type = resized_mime

    if len(data) > MEDIA_COVER_MAX_BYTES:
      self._log_media_cover_warning(
        entity_id,
        "resized_too_large",
        "Tab5 media cover skipped for %s: resized %s bytes > %s",
        entity_id,
        len(data),
        MEDIA_COVER_MAX_BYTES,
      )
      return

    cover_payload = {
      "entity_picture_data": base64.b64encode(data).decode("ascii"),
      "entity_picture_mime": content_type or "image/*",
      "entity_picture_bytes": len(data),
    }
    self._media_cover_cache[url] = cover_payload
    while len(self._media_cover_cache) > MEDIA_COVER_CACHE_MAX:
      self._media_cover_cache.pop(next(iter(self._media_cover_cache)))
    payload.update(cover_payload)
    _LOGGER.debug(
      "Tab5 media cover attached for %s: %s bytes, base64=%s chars",
      entity_id,
      len(data),
      len(cover_payload["entity_picture_data"]),
    )


  async def _async_send_start_rekey(self, _now: Any = None) -> None:
    """Ask the panel for a new session once the subscription is active."""
    self._unsub_start_rekey = None
    channel = self._command_channel
    if channel is None or channel.session is not None:
      return
    rekey = channel.rekey(force=True)
    if rekey:
      await mqtt.async_publish(self.hass, rekey[0], rekey[1], qos=0, retain=False)
      _LOGGER.debug("HomeTiles encrypted rekey sent to %s", self.base_topic)

  def _command_handlers(self) -> Dict[str, Any]:
    """Command leaf -> handler, shared by plain and sealed commands."""
    return {
      "scene": self._async_handle_scene_command,
      "light": self._async_handle_light_command,
      "switch": self._async_handle_switch_command,
      "value": self._async_handle_value_command,
      "media": self._async_handle_media_command,
      "climate": self._async_handle_climate_command,
      "cover": self._async_handle_cover_command,
      "camera": self._async_handle_camera_command,
      "fan": self._async_handle_fan_command,
      "vacuum": self._async_handle_vacuum_command,
      "lock": self._async_handle_lock_command,
      "alarm": self._async_handle_alarm_command,
      "entities": self._async_handle_entities_command,
      "tiles": self._async_handle_tiles_command,
    }

  # ---- Entity picker of the panel's Web Admin (entity_search.py) ----

  def _released_for_list(self, key: str) -> List[str]:
    """The entities of one picker list this panel may use without a password:
    every panel's releases, also those this panel does not get yet."""
    names = entity_search.LIST_ATTRS.get(key, (key,))
    return _unique_entities([item for name in names for item in self._released.get(name, getattr(self, name, []))])

  def _search_only_entities(self, key: str, full: bool) -> List[str]:
    """The entities of a list that is searched only (entity_search.py
    SEARCH_ONLY_DOMAINS): with a Web Admin password every Home Assistant
    entity of its domains, else every panel's releases of them."""
    domains = entity_search.SEARCH_ONLY_DOMAINS[key]
    if full:
      return [state.entity_id for state in self.hass.states.async_all(domains or None)]
    released = _unique_entities([item for items in self._released.values() for item in items])
    return [item for item in released if not domains or entity_search.entity_domain(item) in domains]

  def _panel_secured(self) -> bool:
    """The panel's last sealed declaration stated a Web Admin password (it
    declares again whenever the password changes)."""
    declaration = self._panel_declaration
    return bool(declaration) and declaration.get("secured") is True

  def panel_may_play_on(self, entity_id: str) -> bool:
    """A media player of the panel's Audio page may play its sounds: any one
    with a Web Admin password, else only one released to the panels (like
    panel_may_watch)."""
    if self._panel_secured():
      return True
    return any(entity_id in entities for entities in self._released.values())

  def _apply_sound_request(self, *, log: bool) -> None:
    """The panel's speaker list with only the speakers it may play on; the
    rest (its own speaker, the music's percent while Assist runs) stays as
    the panel sent it."""
    request = self._sound_request
    if request is None:
      return
    targets, refused = request.released(self.panel_may_play_on)
    if refused and log:
      # A control that does nothing must say why (user 2026-12-08).
      _LOGGER.warning(
        "HomeTiles speakers %s on %s not used: not released to the panels "
        "(release them, or set a Web Admin password on the panel)",
        ", ".join(refused), self.base_topic)
    self.sound_targets = targets

  async def _async_load_sound_request(self) -> None:
    """The panel's last speaker list, until the panel sends it again."""
    data = await self._sound_store.async_load()
    request = stored_speakers(data)
    if request is None:
      return
    self._sound_request = request
    self._sound_request_saved = data.get("request")
    self._apply_sound_request(log=False)

  async def _async_save_sound_request(self, payload: Any) -> None:
    data = speakers_store_data(payload)
    if data is None or data["request"] == self._sound_request_saved:
      return
    self._sound_request_saved = data["request"]
    await self._sound_store.async_save(data)

  async def _async_handle_sound_request(self, msg: ReceiveMessage) -> None:
    """{base}/stat/sound (sound_targets.py): the speaker list, a chime for
    them, or the Listen button's test."""
    request = parse_sound_request(msg.payload)
    if request is None:
      _LOGGER.debug("HomeTiles sound request from %s ignored: invalid", self.base_topic)
      return
    if request["op"] == "speakers":
      self._sound_request = request["targets"]
      self._apply_sound_request(log=True)
      await self._async_save_sound_request(msg.payload)
      return
    if not self._sound_limiter.allow(monotonic()):
      _LOGGER.debug("HomeTiles sound request from %s dropped: too many", self.base_topic)
      return
    if request["op"] == "chime":
      # The speakers with the chime's switch play it; the lowering ones go
      # down for its length (the panel plays its own part itself).
      path = chime_path(request["chime"], request["repeats"])
      await self.async_duck_for(chime_seconds(request["chime"], request["repeats"]))
      for speaker in self.sound_targets.with_role(CHIME_SWITCH[request["role"]]):
        await self.async_play_on_speaker(
          speaker.entity, path, chime_level(speaker.volume, request["volume"], request["boost"]))
      return
    if request["op"] == "duck_test":
      # The lowering's Test button: down while the test chime plays on the
      # message speakers, then back.
      await self.async_duck_for(chime_seconds(TEST_CHIME, 1))
      for speaker in self.sound_targets.with_role("notify"):
        await self.async_play_on_speaker(speaker.entity, chime_path(TEST_CHIME, 1), speaker_level(speaker.volume))
      return
    entity = request["entity"]
    if self.sound_targets.volume_of(entity) is None and not self.panel_may_play_on(entity):
      _LOGGER.warning("HomeTiles test sound on %s for %s refused: not released to the panels",
                      entity, self.base_topic)
      return
    await self.async_play_on_speaker(entity, chime_path(TEST_CHIME, 1), speaker_level(request["volume"]))

  async def async_play_on_speaker(self, entity_id: str, path_or_url: str, level: int) -> bool:
    """One of the panel's sounds on a media player: as an announcement over
    what plays, at `level` percent, where the player can; otherwise it just
    plays at the player's volume. The player's own volume is never set, so
    its music comes back at the level it had."""
    if level <= 0:
      return False
    state = self.hass.states.get(entity_id)
    if state is None or state.state in ("unavailable", "unknown"):
      _LOGGER.debug("HomeTiles sound for %s not played on %s: unavailable", self.base_topic, entity_id)
      return False
    try:
      features = int(state.attributes.get("supported_features") or 0)
    except (TypeError, ValueError):
      features = 0
    announce = bool(features & MediaPlayerEntityFeature.MEDIA_ANNOUNCE)
    url = async_process_play_media_url(self.hass, path_or_url)
    # The integration decides where the announcement's level goes (Sonos,
    # Squeezebox, Music Assistant).
    registry_entry = er.async_get(self.hass).async_get(entity_id)
    platform = str(getattr(registry_entry, "platform", "") or "")
    domain, service, data = play_call(platform, entity_id, url, level, announce)
    if domain != "media_player" and not self.hass.services.has_service(domain, service):
      domain, service, data = play_call("", entity_id, url, level, announce)
    try:
      await self.hass.services.async_call(domain, service, data, blocking=False)
    except Exception as err:  # noqa: BLE001 - one speaker must not stop the others
      _LOGGER.warning("HomeTiles sound for %s on %s failed: %s", self.base_topic, entity_id, err)
      return False
    return True

  def _lowering_entities(self) -> list:
    """The media players the Audio page lowers: those with the switch, and
    the panel's own speaker when its switch is on."""
    targets = self.sound_targets
    entities = [speaker.entity for speaker in targets.with_role("lower")]
    if targets.panel_lower and self.entry is not None:
      own = er.async_get(self.hass).async_get_entity_id(
        "media_player", DOMAIN, speaker_unique_id(entry_device_id(self.entry)))
      if own and own not in entities:
        entities.append(own)
    return entities

  async def async_duck_speakers(self, reason: str = "assist") -> None:
    """A sound plays or Assist listens: the lowering speakers that play music
    go to their "duck" percent (sound_targets.py) until nothing holds them
    (async_restore_speakers)."""
    self._duck_holds.add(reason)
    targets = self.sound_targets
    if targets.duck >= 100:
      return
    for entity_id in self._lowering_entities():
      if entity_id in self._ducked:
        continue
      state = self.hass.states.get(entity_id)
      plan = duck_volume(state.state if state else None,
                         state.attributes.get("volume_level") if state else None, targets.duck)
      if plan is None:
        continue
      self._ducked[entity_id] = plan
      _LOGGER.debug("HomeTiles music on %s lowered for %s (%s): %.2f -> %.2f",
                    entity_id, self.base_topic, reason, plan[0], plan[1])
      await self._async_volume_set(entity_id, plan[1])
    if self._ducked and self._duck_cancel is None:
      self._duck_cancel = async_call_later(self.hass, DUCK_MAX_S, self._async_duck_timeout)

  async def async_duck_for(self, seconds: float) -> None:
    """A sound of `seconds`: lowered until it ends; a newer one extends it."""
    if self._duck_sound_cancel is not None:
      self._duck_sound_cancel()
    self._duck_sound_cancel = async_call_later(self.hass, seconds, self._async_sound_over)
    await self.async_duck_speakers("sound")

  async def _async_sound_over(self, _now) -> None:
    self._duck_sound_cancel = None
    await self.async_restore_speakers("sound")

  async def _async_duck_timeout(self, _now) -> None:
    self._duck_cancel = None
    await self._async_restore_all_speakers()

  async def _async_restore_all_speakers(self) -> None:
    if self._duck_sound_cancel is not None:
      self._duck_sound_cancel()
      self._duck_sound_cancel = None
    self._duck_holds.clear()
    await self.async_restore_speakers("assist")

  async def async_restore_speakers(self, reason: str = "assist") -> None:
    """`reason` is over: once nothing holds them, each lowered speaker goes
    back to its volume, unless somebody changed it meanwhile."""
    self._duck_holds.discard(reason)
    if self._duck_holds:
      return
    if self._duck_cancel is not None:
      self._duck_cancel()
      self._duck_cancel = None
    ducked, self._ducked = self._ducked, {}
    for entity_id, (saved, lowered) in ducked.items():
      state = self.hass.states.get(entity_id)
      if state is None or not restore_due(state.attributes.get("volume_level"), lowered):
        _LOGGER.debug("HomeTiles music on %s left as it is: its volume changed meanwhile", entity_id)
        continue
      _LOGGER.debug("HomeTiles music on %s back to %.2f for %s", entity_id, saved, self.base_topic)
      await self._async_volume_set(entity_id, saved)

  async def _async_volume_set(self, entity_id: str, level: float) -> None:
    try:
      await self.hass.services.async_call(
        "media_player", "volume_set", {"entity_id": entity_id, "volume_level": level}, blocking=False)
    except Exception as err:  # noqa: BLE001 - one speaker must not stop the others
      _LOGGER.warning("HomeTiles volume of %s for %s not set: %s", entity_id, self.base_topic, err)

  def panel_may_watch(self, entity_id: str) -> bool:
    """A message rule of the panel may read this entity's state
    (message_sources.py): any entity with a Web Admin password, else only one
    released to the panels."""
    if self._panel_secured():
      return True
    return any(entity_id in entities for entities in self._released.values())

  def _energy_categories(self) -> set:
    """The Energy dashboard categories the entry's Energy Dashboard options
    release to the panels: without a Web Admin password the only ones in the
    configuration, the search and the energy answers."""
    categories = set()
    if self.entry.data.get(CONF_ENERGY_ELECTRICITY):
      categories.update({"solar", "grid", "battery", "device"})
    if self.entry.data.get(CONF_ENERGY_GAS):
      categories.add("gas")
    if self.entry.data.get(CONF_ENERGY_WATER):
      categories.update({"water", "device_water"})
    return categories

  async def _energy_search_entries(self, full: bool) -> List[Dict[str, str]]:
    """The Energy dashboard's sources for the picker's energy list: every one
    with a Web Admin password, else the released categories. Names carry their
    unit, like the panel's own energy list; icons are the ones the panel's
    Energy tiles show."""
    categories = None if full else self._energy_categories()
    if categories is not None and not categories:
      return []
    found: List[Dict[str, str]] = []
    for entry in await self._build_energy_meta(categories):
      name = str(entry.get("name") or entry["id"])
      unit = str(entry.get("unit") or "").strip()
      if unit and not name.lower().endswith(f"({unit.lower()})"):
        name = f"{name} ({unit})"
      found.append({"v": entry["id"], "t": name, "i": _energy_source_icon(entry), "a": "", "d": ""})
    return found

  def _search_entries(self, entity_ids: Iterable[str]) -> List[Dict[str, str]]:
    """Name, area and device of entities, the picker's search fields."""
    entities = er.async_get(self.hass)
    devices = dr.async_get(self.hass)
    areas = ar.async_get(self.hass)
    area_names: Dict[str, str] = {}
    found: List[Dict[str, str]] = []
    for entity_id in entity_ids:
      state = self.hass.states.get(entity_id)
      entry = entities.async_get(entity_id)
      device = devices.async_get(entry.device_id) if entry is not None and entry.device_id else None
      area_id = (getattr(entry, "area_id", None) if entry is not None else None) or (
        device.area_id if device is not None else None)
      if area_id and area_id not in area_names:
        area = areas.async_get_area(area_id)
        area_names[area_id] = area.name if area is not None else ""
      found.append({
        "v": entity_id,
        "t": state.name if state is not None else entity_id,
        "a": area_names.get(area_id, "") if area_id else "",
        "d": (device.name_by_user or device.name or "") if device is not None else "",
      })
    return found

  def _search_icon(self, entity_id: str) -> str:
    state = self.hass.states.get(entity_id)
    if state is None:
      return ""
    if entity_id.startswith("media_player."):
      return _extract_media_player_mdi_icon(state, self.hass) or ""
    if _is_weather_entity(entity_id):
      return _weather_icon_from_state(state, self.hass) or ""
    return _extract_mdi_icon(state, self.hass) or ""

  async def _async_handle_entities_command(self, msg: Any) -> None:
    """Search for the picker: every entity of the list's domains with a Web
    Admin password on the panel (the Lock/Alarm rule), else the released ones."""
    if not isinstance(msg, _OpenedCommand):
      return
    request = entity_search.parse_search(msg.payload)
    if request is None:
      if self._secure_log_due("entities_invalid"):
        _LOGGER.warning("HomeTiles panel %s sent an invalid entity search", self.base_topic)
      return
    full = self._access_secured(msg, request)
    if request["list"] == entity_search.PLACES_LIST:
      # Nothing here is sensitive: zones and towns, no Web Admin password needed.
      for part in entity_search.pack_answer(request["id"], await self._places_entries(request["q"]), True, False):
        if not await self._async_publish_sealed_data("entities", part):
          return
      return
    if request["list"] == entity_search.ENERGY_LIST:
      entries = await self._energy_search_entries(full)
    else:
      if request["list"] in entity_search.SEARCH_ONLY_DOMAINS:
        entity_ids = self._search_only_entities(request["list"], full)
      elif full:
        entity_ids = [state.entity_id for state in self.hass.states.async_all(entity_search.LIST_DOMAINS[request["list"]])]
      else:
        entity_ids = self._released_for_list(request["list"])
      # The Bridge's own cameras have their own source at the Camera tile.
      entries = self._search_entries([item for item in entity_ids if source_id_of(item) is None])
    results, more = entity_search.search(entries, request["q"], offset=request["o"])
    # Icons only for what the panel gets: icon translations load per
    # integration. Energy sources bring their own.
    missing = [item for item in results if not item.get("i")]
    await entity_icons.async_load_entity_icons(self.hass, [item["v"] for item in missing])
    for item in missing:
      item["i"] = self._search_icon(item["v"])
    for part in entity_search.pack_answer(request["id"], results, full, more):
      if not await self._async_publish_sealed_data("entities", part):
        return

  async def _places_entries(self, query: str) -> List[Dict[str, str]]:
    """The radar's places: Home Assistant's home and zones, then towns by name."""
    words = [word for word in query.casefold().split() if word]
    zones = [{"v": state.entity_id, "t": state.name, "d": "Home Assistant"}
             for state in self.hass.states.async_all("zone")]
    zones = [item for item in zones if entity_search.matches(item, words)]
    zones.sort(key=lambda item: (item["v"] != "zone.home", item["t"].casefold()))
    for item in zones:
      item["i"] = self._search_icon(item["v"])
    search = self.hass.data.get(DOMAIN, {}).get("_search_places")
    if search is None or len(query) < 2:
      return zones
    places = [{"v": f"geo:{lat:.4f},{lon:.4f}", "t": name, "a": region, "d": country}
              for name, region, country, lat, lon in await search(query)]
    return zones + places

  async def _async_handle_tiles_command(self, msg: Any) -> None:
    """The panel declares every entity it uses; a complete declaration
    replaces the previous one. Entities beyond the released lists are served
    only with a Web Admin password on the panel (the Lock/Alarm rule); an
    "own" declaration narrows the panel to its own entry's releases and its
    declared entities. Each complete version is acknowledged, so the panel
    stops repeating it."""
    if not isinstance(msg, _OpenedCommand):
      return
    part = entity_search.parse_declaration(msg.payload)
    if part is None:
      if self._secure_log_due("tiles_invalid"):
        _LOGGER.warning("HomeTiles panel %s sent an invalid entity declaration", self.base_topic)
      return
    complete = self._declaration_parts.add(part)
    if complete is None:
      return
    lists, web_auth, own = complete
    declaration = {"lists": lists, "secured": self._access_secured(msg, {"web_auth": web_auth}), "own": own}
    changed = declaration != self._panel_declaration
    before = set(self.tracked_entities)
    if changed:
      self._panel_declaration = declaration
      await self._async_save_panel_entities()
      self._refresh_runtime_entity_lists()
      # A Web Admin password set or removed changes which speakers it may use.
      self._apply_sound_request(log=True)
    sources = self._camera_sources()
    if sources is not None and await sources.async_set_panel(
        str(entry_device_id(self.entry)), clean_sources(self._declaration_parts.sources),
        clean_radar_source(self._declaration_parts.radar_source)):
      self._refresh_runtime_entity_lists()
      changed = True
    await self._async_publish_source_status()
    if changed or not self._declaration_logged:
      # The first declaration after a start and every change.
      self._declaration_logged = True
      _LOGGER.info(
        "HomeTiles panel %s declared %d entities%s%s; it gets %d entities (%d before)",
        self.base_topic, sum(len(ids) for ids in lists.values()), ", only its own" if own else "",
        ", with a Web Admin password" if declaration["secured"] else "", len(self.tracked_entities), len(before))
    if changed:
      await self.async_publish_config_to_device()
      await self.async_publish_snapshot([item for item in self.tracked_entities if item not in before])
    await self._async_publish_sealed_data("tiles", json.dumps({"v": part["v"]}))

  async def _async_load_panel_entities(self) -> None:
    """The last declaration of this pairing; another pairing key ignores it."""
    channel = self._command_channel
    if channel is None:
      return
    data = await self._panel_entities_store.async_load()
    if not isinstance(data, dict) or data.get("key_id") != channel.keys.key_id:
      return
    declaration = data.get("declaration")
    if not isinstance(declaration, dict):
      # Bridge v0.9.0b13 kept the served lists of a secured declaration.
      declaration = {"lists": data.get("lists"), "secured": True, "own": False}
    lists = entity_search.clean_lists(declaration.get("lists"))
    if lists is not None:
      self._panel_declaration = {"lists": lists, "secured": declaration.get("secured") is True,
                                 "own": declaration.get("own") is True}

  async def _async_save_panel_entities(self) -> None:
    channel = self._command_channel
    if channel is None:
      return
    await self._panel_entities_store.async_save(
      {"key_id": channel.keys.key_id, "declaration": self._panel_declaration})

  def _secure_log_due(self, reason: str, interval: float = 60.0) -> bool:
    now = monotonic()
    last = self._secure_log_at.get(reason)
    if last is not None and now - last < interval:
      return False
    self._secure_log_at[reason] = now
    return True

  async def _async_handle_secure_panel_message(self, msg: ReceiveMessage) -> None:
    """Open a sealed panel message and run the command it carries."""
    channel = self._command_channel
    if channel is None or getattr(msg, "retain", False):
      return
    previous_session = channel.session
    action, value = channel.handle_panel_message(msg.payload)
    if action == "reply":
      topic, payload = value
      await mqtt.async_publish(self.hass, topic, payload, qos=0, retain=False)
      # A hello gets a new session; a command for an unknown session a rekey.
      new_session = channel.session != previous_session
      _LOGGER.debug(
        "HomeTiles encrypted %s sent to %s",
        "session" if new_session else "rekey", self.base_topic,
      )
      if channel.removing and new_session:
        unpair = channel.seal_unpair()
        if unpair:
          await mqtt.async_publish(self.hass, unpair[0], unpair[1], qos=0, retain=False)
          _LOGGER.info("HomeTiles asked panel %s to turn encryption off", self.base_topic)
      return
    if action == "unpair":
      if not channel.removing:
        _LOGGER.warning(
          "HomeTiles panel %s turned encryption off; its unencrypted commands are accepted again",
          self.base_topic,
        )
        self._notify_pairing(
          f"Encryption was turned off on the display ({self.entry.title}). "
          "The Bridge accepts its unencrypted commands again."
        )
      self._drop_pairing()
      return
    if action != "command":
      if value in ("rejected", "other_key"):
        # Wrong code on one side, or somebody else publishing on this topic.
        if self._secure_log_due(value):
          _LOGGER.warning(
            "HomeTiles encrypted command for %s ignored (%s)", self.base_topic,
            "authentication failed" if value == "rejected" else "other pairing code",
          )
      elif self._secure_log_due(str(value), 10.0):
        _LOGGER.debug("HomeTiles encrypted message for %s ignored (%s)", self.base_topic, value)
      return
    leaf, body = value
    handler = self._command_handlers().get(leaf)
    try:
      text = body.decode("utf-8")
    except UnicodeDecodeError:
      return
    if handler is not None:
      await handler(_OpenedCommand(f"{self.base_topic}/cmnd/{leaf}", text))

  async def _async_handle_secure_status(self, msg: ReceiveMessage) -> None:
    """Track the panel's retained pairing status (it grants nothing)."""
    self.command_status = parse_command_status(msg.payload)
    channel = self._command_channel
    state = self.command_status["state"]
    kid = self.command_status["kid"]
    if channel is None:
      return
    if channel.removing:
      # The panel shows no pairing, or another one: nothing left to turn off.
      if state == "off" or (kid is not None and kid != channel.keys.key_id):
        _LOGGER.info("HomeTiles panel %s turned encryption off", self.base_topic)
        self._drop_pairing()
        return
    elif state == "off":
      # Anyone on the broker can publish this status, so it removes nothing.
      if self._secure_log_due("status_off", 3600.0):
        _LOGGER.warning(
          "HomeTiles panel %s reports encryption off, but the Bridge still has its key "
          "and ignores its unencrypted commands; turn encryption off under Configure > Security",
          self.base_topic,
        )
        self._notify_pairing(
          f"The display ({self.entry.title}) reports that encryption is off, but the Bridge still "
          "has its key and ignores its unencrypted commands. If you turned encryption off "
          "on the display, turn it off under Configure > Security as well."
        )
      return
    if kid is None:
      return
    if kid != channel.keys.key_id:
      if self._secure_log_due("status_kid"):
        _LOGGER.warning(
          "HomeTiles panel %s uses another key; turn encryption off under "
          "Configure > Security and set it up on the display again",
          self.base_topic,
        )
      return
    if channel.session is None:
      rekey = channel.rekey()
      if rekey:
        await mqtt.async_publish(self.hass, rekey[0], rekey[1], qos=0, retain=False)
        _LOGGER.debug("HomeTiles encrypted rekey sent to %s", self.base_topic)

  def _drop_pairing(self) -> None:
    """Forget the pairing key; the update listener reloads the entry unpaired."""
    self._command_channel = None
    self.hass.config_entries.async_update_entry(
      self.entry,
      data=without_pairing(self.entry.data),
      options=without_pairing(self.entry.options),
    )

  def _notify_pairing(self, message: str) -> None:
    persistent_notification.async_create(
      self.hass, message, title="HomeTiles Bridge",
      notification_id=f"{DOMAIN}_{self.entry.entry_id}_pairing",
    )

  async def _async_handle_pair_message(self, msg: ReceiveMessage) -> None:
    """A pairing message from the panel ({base}/pair/panel)."""
    if getattr(msg, "retain", False):
      return
    runtime = self.hass.data.get(DOMAIN, {}).get(DATA_LINK)
    if runtime is not None and self.device_id and self.device_id in runtime.pending:
      # A setup dialog switches this panel to the direct link and pairs it
      # itself; the entry's own (MQTT) pairing would refuse as "paired".
      return
    # A removal in progress counts as paired: the panel turns it off first.
    events = self._pairing.handle(msg.payload, paired=self._command_channel is not None)
    await self._async_apply_pairing_events(events)

  def pairing_number(self, attempt_id: Optional[str]) -> Optional[str]:
    """The number of a pairing attempt the user can still answer ("061 806")."""
    return self._pairing.number(attempt_id)

  async def async_answer_pairing(
    self, attempt_id: Optional[str], accept: bool, flow_id: Optional[str] = None,
  ) -> str:
    """The user's answer on the pairing card (config_flow.py); the card stays open."""
    outcome, events = self._pairing.answer(attempt_id, accept)
    self._answering_flow_id = flow_id
    try:
      await self._async_apply_pairing_events(events)
    finally:
      self._answering_flow_id = None
    return outcome

  async def _async_pairing_tick(self, _now: Any = None) -> None:
    self._unsub_pairing_tick = None
    await self._async_apply_pairing_events(self._pairing.tick())

  def _schedule_pairing_tick(self) -> None:
    if self._pairing.active and self._unsub_pairing_tick is None:
      self._unsub_pairing_tick = async_call_later(self.hass, PAIRING_TICK_S, self._async_pairing_tick)
    elif not self._pairing.active and self._unsub_pairing_tick is not None:
      self._unsub_pairing_tick()
      self._unsub_pairing_tick = None

  async def _async_apply_pairing_events(self, events: List[Tuple[str, Any]]) -> None:
    for event, value in events:
      if event == "send":
        await mqtt.async_publish(self.hass, self._pairing.bridge_topic, value, qos=0, retain=False)
      elif event == "prompt":
        _LOGGER.info(
          "HomeTiles panel %s asks to set up encryption; compare the number in Home Assistant", self.base_topic,
        )
        self._show_pairing_card(value[0])
      elif event == "closed":
        _LOGGER.info("HomeTiles encryption setup of %s ended (%s)", self.base_topic, value)
        self._close_pairing_card()
      elif event == "refused":
        if value == "paired" and self._secure_log_due("pair_paired"):
          _LOGGER.warning(
            "HomeTiles panel %s asks to set up encryption, but the Bridge still has its key; "
            "turn encryption off under Configure > Security first",
            self.base_topic,
          )
        elif self._secure_log_due(f"pair_{value}", 10.0):
          _LOGGER.debug("HomeTiles encryption setup of %s refused (%s)", self.base_topic, value)
      elif event == "paired":
        self._close_pairing_card()
        self._store_pairing(value)
    self._schedule_pairing_tick()

  def _show_pairing_card(self, attempt_id: str) -> None:
    """A card under Discovered; config_flow.async_step_pairing_confirm shows the number."""
    discovery_flow.async_create_flow(
      self.hass,
      DOMAIN,
      context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
      data={DISCOVERY_PAIRING_ENTRY: self.entry.entry_id, DISCOVERY_PAIRING_ATTEMPT: attempt_id},
    )

  def _close_pairing_card(self) -> None:
    flows = self.hass.config_entries.flow
    unique_id = f"{PAIRING_UNIQUE_ID_PREFIX}{self.entry.entry_id}"
    for flow in flows.async_progress_by_handler(DOMAIN, match_context={"unique_id": unique_id}):
      # The card that is answering closes itself with its result.
      if flow["flow_id"] != self._answering_flow_id:
        flows.async_abort(flow["flow_id"])

  def _store_pairing(self, pairing_key: bytes) -> None:
    """Keep the pairing key; the update listener reloads the entry paired."""
    _LOGGER.info("HomeTiles encryption set up for %s (key id %s)", self.base_topic, CommandKeys(pairing_key).key_id)
    self.hass.config_entries.async_update_entry(
      self.entry,
      data=with_pairing_key(self.entry.data, pairing_key),
      options=without_pairing(self.entry.options),
    )

  async def _async_publish_sealed_data(self, kind: str, text: str) -> bool:
    """Send a stream-token message to a paired panel; never unencrypted."""
    channel = self._command_channel
    sealed = channel.seal_data(kind, text.encode("utf-8"))
    if sealed is None:
      rekey = channel.rekey()
      if rekey:
        await mqtt.async_publish(self.hass, rekey[0], rekey[1], qos=0, retain=False)
      if self._secure_log_due(f"no_session_{kind}", 10.0):
        _LOGGER.debug("HomeTiles %s message for %s dropped: no encrypted session", kind, self.base_topic)
      return False
    await mqtt.async_publish(self.hass, sealed[0], sealed[1], qos=0, retain=False)
    return True

  async def _async_publish_camera_status(self, payload: Dict[str, Any]) -> None:
    """Answer a camera command; the answer can carry a stream token."""
    text = json.dumps(payload)
    channel = self._command_channel
    if channel is not None and not channel.removing:
      await self._async_publish_sealed_data("camera", text)
      return
    await mqtt.async_publish(
      self.hass, f"{self.base_topic}/stat/camera", text, qos=0, retain=False,
    )

  async def async_publish_local_camera_command(self, text: str) -> None:
    """Snapshot, stream and pause requests for the panel's own camera."""
    channel = self._command_channel
    if channel is not None and not channel.removing:
      await self._async_publish_sealed_data("local_camera", text)
      return
    await mqtt.async_publish(
      self.hass, local_camera_command_topic(self.base_topic), text, qos=0, retain=False,
    )

  async def async_publish_audio_command(self, text: str) -> None:
    """Play, stop and volume commands for the panel's own speaker."""
    channel = self._command_channel
    if channel is not None and not channel.removing:
      await self._async_publish_sealed_data("audio", text)
      return
    await mqtt.async_publish(
      self.hass, audio_command_topic(self.base_topic), text, qos=0, retain=False,
    )

  async def async_create_audio_stream(self, url: str, rate: int, start_ms: int = 0,
                                      live: bool = False, local: bool = False) -> str:
    """A clip decoded by the Bridge (audio_stream.py): the tcp:// URL for the panel.

    The panel connects to the camera listener with the URL's one-time token
    and receives the clip as PCM, from start_ms on; live is a camera's sound,
    local a file path the Bridge chose itself (a timer's own sound).
    """
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is None or manager.tcp_port is None or not self.device_id:
      raise ValueError("audio_stream_unavailable")
    if self._device_ip:
      source_ip = await ha_network.async_get_source_ip(self.hass, target_ip=self._device_ip)
    else:
      source_ip = await ha_network.async_get_source_ip(self.hass)
    source_ip = advertised_host(source_ip, self._advertise_host)
    session = manager.audio_streams.create_session(self.device_id, url, rate, start_ms, live, local)
    return manager.stream_url(source_ip, session.token)

  def audio_stream_url(self) -> str | None:
    """The source of the panel's Bridge-decoded clip while one plays or waits."""
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is None or not self.device_id:
      return None
    session = manager.audio_streams.current(self.device_id)
    return session.url if session is not None else None

  def set_audio_stream_paused(self, paused: bool) -> None:
    """A paused panel acknowledges nothing; its clip may wait (audio_stream.py)."""
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is not None and self.device_id:
      manager.audio_streams.set_paused(self.device_id, paused)

  def stop_audio_stream(self) -> None:
    """End the panel's Bridge-decoded clip and its FFmpeg."""
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is not None and self.device_id:
      manager.audio_streams.stop_device(self.device_id)

  def _camera_sound_session(self, source: str | None = None):
    """The panel's running camera sound (of source, when given), if any."""
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is None or not self.device_id:
      return None
    session = manager.audio_streams.current(self.device_id)
    if session is None or not session.live or (source is not None and session.url != source):
      return None
    return session

  def _start_camera_sound(self, entity_id: str, source: str) -> None:
    """The camera's sound with its picture, when its stream has an audio track.

    The panel announces it can play it ("audio" in its camera open). Popup
    and full screen each send an open; a sound already running for the same
    stream keeps running.
    """
    self._camera_sound_entity = entity_id
    if self._camera_sound_session(source) is not None:
      return
    if self._camera_sound_task is not None:
      self._camera_sound_task.cancel()
    self._camera_sound_task = self.hass.async_create_background_task(
      self._async_start_camera_sound(entity_id, source),
      f"HomeTiles camera sound {entity_id}",
    )

  async def _async_start_camera_sound(self, entity_id: str, source: str) -> None:
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
    if manager is None:
      return
    now = monotonic()
    cached = self._camera_sound_probes.get(source)
    if cached is not None and now - cached[1] < CAMERA_SOUND_PROBE_CACHE_SECONDS:
      probe = cached[0]
    else:
      probe = await async_probe_camera(manager.audio_streams.binary(), source)
      self._camera_sound_probes[source] = (probe, now)
    if self._camera_sound_entity != entity_id:
      return
    if not probe.has_audio:
      # Another camera's sound must not run under this picture.
      if self._camera_sound_session() is not None:
        manager.audio_streams.finish_device(self.device_id)
      _LOGGER.debug("HomeTiles camera %s has no sound", entity_id)
      return
    try:
      url = await self.async_create_audio_stream(source, AUDIO_RATE_SPEECH, 0, live=True)
    except ValueError as err:
      _LOGGER.debug("HomeTiles camera sound for %s not started: %s", entity_id, err)
      return
    lead_ms = camera_sound_lead_ms(probe, CAMERA_STREAM_DECODE_THREADS)
    await self.async_publish_audio_command(
      build_play_command(new_request_id(), url, live=True, lead_ms=lead_ms))
    _LOGGER.info(
      "HomeTiles camera sound for %s started on the panel (picture %s FPS, sound %d ms ahead)",
      entity_id, f"{probe.fps:g}" if probe.fps else "?", lead_ms)

  def _finish_camera_sound(self) -> None:
    """The camera closed: its sound ends after what the panel still holds."""
    self._camera_sound_entity = None
    if self._camera_sound_task is not None:
      self._camera_sound_task.cancel()
      self._camera_sound_task = None
    if self._camera_sound_session() is not None:
      manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")
      manager.audio_streams.finish_device(self.device_id)

  async def async_publish_assist_command(self, text: str) -> None:
    """Start and stop commands for the panel's own microphone."""
    channel = self._command_channel
    if channel is not None and not channel.removing:
      await self._async_publish_sealed_data("assist", text)
      return
    await mqtt.async_publish(
      self.hass, assist_command_topic(self.base_topic), text, qos=0, retain=False,
    )

  async def async_publish_messages_command(self, text: str) -> None:
    """The status card's message list (panel_messages.py)."""
    channel = self._command_channel
    if channel is not None and not channel.removing:
      await self._async_publish_sealed_data("messages", text)
      return
    await mqtt.async_publish(
      self.hass, messages_command_topic(self.base_topic), text, qos=0, retain=False,
    )

  async def _async_handle_connected(self, msg: ReceiveMessage) -> None:
    """Handle Tab5 connection event."""
    if msg.payload == "1":
      _LOGGER.debug("Tab5 connected -> push config + snapshot")
      await self.async_publish_config_to_device(force=True)
      await self.async_publish_snapshot()
      self._schedule_config_refresh()

  async def _async_handle_ip(self, msg: ReceiveMessage) -> None:
    """Mirror the panel's current LAN IP onto the device's configuration_url,
    so the HA device page gets a working link into the panel's own web-admin
    UI. Retained on the firmware side, so this also fires right after
    subscribe with whatever IP the panel last connected from."""
    ip = msg.payload.strip()
    if not ip or not self.device_id:
      return
    try:
      self._device_ip = str(ip_address(ip))
    except ValueError:
      _LOGGER.warning("Tab5 reported an invalid LAN IP: %s", ip)
      return
    device_reg = dr.async_get(self.hass)
    device = find_entry_device(
      device_reg, (DOMAIN, self.device_id), self.entry.entry_id
    )
    if not device:
      return
    url = f"http://{ip}/"
    if device.configuration_url != url:
      device_reg.async_update_device(device.id, configuration_url=url)

  async def _async_handle_request(self, msg: ReceiveMessage) -> None:
    """Handle explicit bridge refresh requests."""
    request = msg.payload.strip().lower()
    force = request in {"force", "1", "full"}
    _LOGGER.debug(
      "Tab5 requested bridge refresh via %s (forced=%s)",
      msg.topic,
      force,
    )
    await self.async_publish_config_to_device(force=force)
    await self.async_publish_snapshot()

  async def _async_handle_state_history_request(
    self, parsed: Dict[str, Any]
  ) -> None:
    """Handle bounded history for a configured textual sensor state."""
    entity_id = str(parsed.get("entity_id") or "").strip()

    async def _publish_error(code: str) -> None:
      _LOGGER.warning(
        "HomeTiles state history request failed for %s: %s",
        entity_id or "<missing>",
        code,
      )
      await mqtt.async_publish(
        self.hass,
        self.history_response_topic,
        json.dumps(
          build_state_history_error(entity_id, code),
          separators=(",", ":"),
        ),
        qos=0,
        retain=False,
      )

    try:
      request = parse_state_history_request(parsed)
    except StateHistoryRequestError as err:
      await _publish_error(err.code)
      return

    if not entity_id:
      await _publish_error("missing_entity_id")
      return
    if not entity_id.startswith("sensor."):
      await _publish_error("invalid_entity_id")
      return
    if entity_id not in self.sensors:
      await _publish_error("entity_not_configured")
      return

    end = dt_util.utcnow()
    start = end - timedelta(hours=request.hours)
    current_state = self.hass.states.get(entity_id)

    def _fetch_state_history_states() -> Tuple[List[Any], bool, datetime]:
      return fetch_bounded_state_history(
        self.hass,
        entity_id,
        start,
        end,
        state_changes_during_period=state_changes_during_period,
        get_last_state_changes=get_last_state_changes,
        recent_limit=request.max_transitions + 1,
      )

    history_available = (
      state_changes_during_period is not None
      or get_last_state_changes is not None
    )
    history_complete = False
    history_complete_until = start
    try:
      if history_available:
        (
          history_states,
          history_complete,
          history_complete_until,
        ) = await get_instance(self.hass).async_add_executor_job(
          _fetch_state_history_states
        )
      else:
        history_states = []
    except Exception:
      _LOGGER.exception(
        "HomeTiles state history Recorder query failed for %s", entity_id
      )
      history_states = []
      history_available = False
      history_complete = False
      history_complete_until = start

    response = build_state_history_response(
      entity_id,
      history_states,
      current_state,
      start,
      end,
      request.hours,
      request.max_transitions,
      history_available=history_available,
      history_complete=history_complete,
      history_complete_until=history_complete_until,
    )
    response_payload = json.dumps(
      response,
      ensure_ascii=False,
      separators=(",", ":"),
    )
    response_bytes = len(response_payload.encode("utf-8"))
    if response_bytes > STATE_HISTORY_MAX_RESPONSE_BYTES:
      await _publish_error("response_too_large")
      return

    _LOGGER.debug(
      "HomeTiles state history response for %s: %d segments, %d activity entries, %d palette entries, %d bytes, complete=%s",
      entity_id,
      len(response["segments"]),
      len(response["activity"]),
      len(response["palette"]),
      response_bytes,
      response["timeline_complete"],
    )
    await mqtt.async_publish(
      self.hass,
      self.history_response_topic,
      response_payload,
      qos=0,
      retain=False,
    )

  async def _async_handle_binary_history_request(
    self, parsed: Dict[str, Any]
  ) -> None:
    """Handle the bounded, versioned binary history protocol."""
    entity_id = str(parsed.get("entity_id") or "").strip()

    async def _publish_error(code: str) -> None:
      _LOGGER.warning(
        "Tab5 binary history request failed for %s: %s",
        entity_id or "<missing>",
        code,
      )
      await mqtt.async_publish(
        self.hass,
        self.history_response_topic,
        json.dumps(
          build_binary_history_error(entity_id, code),
          separators=(",", ":"),
        ),
        qos=0,
        retain=False,
      )

    try:
      request = parse_binary_history_request(parsed)
    except BinaryHistoryRequestError as err:
      await _publish_error(err.code)
      return

    if not entity_id:
      await _publish_error("missing_entity_id")
      return
    if not entity_id.startswith("binary_sensor."):
      await _publish_error("invalid_entity_id")
      return
    if entity_id not in self.binary_sensors:
      await _publish_error("entity_not_configured")
      return

    end = dt_util.utcnow()
    start = end - timedelta(hours=request.hours)
    current_state = self.hass.states.get(entity_id)

    def _state_change_time(state: Any) -> Optional[datetime]:
      value = getattr(state, "last_updated", None)
      if value is None:
        value = getattr(state, "last_changed", None)
      return value if isinstance(value, datetime) else None

    def _fetch_recent_legacy_states() -> Tuple[List[Any], bool, datetime]:
      if get_last_state_changes is None:
        return [], False, start
      recent_limit = request.max_transitions + 1
      recent_history = get_last_state_changes(
        self.hass,
        recent_limit,
        entity_id,
      )
      recent_states = (
        list(recent_history.get(entity_id, [])) if recent_history else []
      )[-recent_limit:]
      complete_until = start
      for state in recent_states:
        moment = _state_change_time(state)
        if moment is not None and moment > complete_until:
          complete_until = moment
      return recent_states, False, complete_until

    def _fetch_recent_tail_states() -> List[Any]:
      if get_last_state_changes is None:
        return []
      recent_history = get_last_state_changes(
        self.hass,
        BINARY_HISTORY_RECORDER_RECENT_ROWS,
        entity_id,
      )
      return (
        list(recent_history.get(entity_id, []))
        if recent_history
        else []
      )[-BINARY_HISTORY_RECORDER_RECENT_ROWS:]

    def _fetch_binary_history_states() -> Tuple[List[Any], bool, datetime]:
      if state_changes_during_period is None:
        return _fetch_recent_legacy_states()

      history_states: List[Any] = []
      cursor = start
      include_start_state = True
      scanned_changes = 0
      complete_until = start

      while scanned_changes < BINARY_HISTORY_RECORDER_MAX_CHANGES:
        page_limit = min(
          BINARY_HISTORY_RECORDER_PAGE_SIZE,
          BINARY_HISTORY_RECORDER_MAX_CHANGES - scanned_changes,
        )
        try:
          page = state_changes_during_period(
            self.hass,
            cursor,
            end,
            entity_id,
            include_start_time_state=include_start_state,
            no_attributes=True,
            limit=page_limit,
          )
        except TypeError:
          # Compatibility fallback stays bounded for older Home Assistant
          # recorder signatures that do not support paged queries.
          if not history_states:
            return _fetch_recent_legacy_states()
          return (
            history_states + _fetch_recent_tail_states(),
            False,
            complete_until,
          )

        candidate_limit = page_limit + (1 if include_start_state else 0)
        candidates = (
          list(page.get(entity_id, []))[:candidate_limit]
          if page
          else []
        )
        page_changes: List[Tuple[datetime, Any]] = []
        if include_start_state:
          for candidate in candidates:
            moment = _state_change_time(candidate)
            if moment is None or moment <= cursor:
              history_states.append(candidate)
              break
        for candidate in candidates:
          moment = _state_change_time(candidate)
          if moment is not None and moment > cursor:
            page_changes.append((moment, candidate))

        if not page_changes:
          return history_states, True, end
        page_changes.sort(key=lambda item: item[0])
        history_states.extend(candidate for _, candidate in page_changes)
        scanned_changes += len(page_changes)
        next_cursor = page_changes[-1][0]
        if next_cursor <= cursor:
          return (
            history_states + _fetch_recent_tail_states(),
            False,
            complete_until,
          )
        cursor = next_cursor
        complete_until = cursor
        include_start_state = False
        if len(page_changes) < page_limit:
          return history_states, True, end

      return (
        history_states + _fetch_recent_tail_states(),
        False,
        complete_until,
      )

    history_available = (
      state_changes_during_period is not None
      or get_last_state_changes is not None
    )
    history_complete = False
    history_complete_until = start
    try:
      if history_available:
        (
          history_states,
          history_complete,
          history_complete_until,
        ) = await get_instance(
          self.hass
        ).async_add_executor_job(_fetch_binary_history_states)
      else:
        history_states = []
    except Exception:
      _LOGGER.exception(
        "Tab5 binary history recorder query failed for %s", entity_id
      )
      history_states = []
      history_available = False
      history_complete = False
      history_complete_until = start

    response = build_binary_history_response(
      entity_id,
      history_states,
      current_state,
      start,
      end,
      request.hours,
      request.max_transitions,
      history_available=history_available,
      history_complete=history_complete,
      history_complete_until=history_complete_until,
    )
    _LOGGER.debug(
      "Tab5 binary history response for %s: %d segments, %d activity entries, complete=%s",
      entity_id,
      len(response["segments"]),
      len(response["activity"]),
      response["timeline_complete"],
    )
    await mqtt.async_publish(
      self.hass,
      self.history_response_topic,
      json.dumps(response, separators=(",", ":")),
      qos=0,
      retain=False,
    )

  async def _async_on_history_request(self, msg: ReceiveMessage) -> None:
    """Bound history requests before they reach the Recorder."""
    # The panel never retains a request; a retained one would be answered
    # again after every Home Assistant restart.
    if getattr(msg, "retain", False):
      return
    if len(msg.payload or "") > HISTORY_REQUEST_MAX_BYTES:
      return
    # Every graph tile of a view asks at once; extra requests wait in line.
    if not await self._history_gate.acquire():
      if self._secure_log_due("history_limited", 60.0):
        _LOGGER.warning(
          "Tab5 history requests for %s are arriving too fast; extra requests are ignored",
          self.device_id or self.base_topic,
        )
      return
    try:
      await self._async_handle_history_request(msg)
    finally:
      self._history_gate.release()

  async def _async_handle_history_request(self, msg: ReceiveMessage) -> None:
    """Handle history requests from the Tab5 popup."""
    if not self.history_response_topic:
      return

    parsed = _try_parse_json(msg.payload)
    if not isinstance(parsed, dict):
      _LOGGER.warning("Tab5 history request ignored (invalid payload): %s", msg.payload)
      return

    history_kind = str(parsed.get("kind") or "").strip().lower()
    if history_kind == "editable":
      if not getattr(msg, "retain", False):
        await self._async_handle_editable_history(parsed)
      return
    if history_kind == STATE_HISTORY_KIND:
      await self._async_handle_state_history_request(parsed)
      return
    if history_kind == BINARY_HISTORY_KIND:
      await self._async_handle_binary_history_request(parsed)
      return

    entity_id = str(parsed.get("entity_id") or "").strip()
    if not entity_id:
      _LOGGER.warning("Tab5 history request ignored (missing entity_id)")
      return
    asked = entity_id
    own = self._own_io_sensor(asked)
    entity_id, own_unit = own or (asked, None)
    # Only configured entities may be read, and the panel's own sensors (the
    # lists learn a new name in Home Assistant only when they are built again).
    # Binary sensors stay allowed for legacy Sensor tiles of firmware before
    # v0.6.9. The numeric protocol has no error field, so an unconfigured
    # entity gets no reply at all.
    if not entity_id or (own is None and entity_id not in self.sensors and entity_id not in self.binary_sensors):
      _LOGGER.debug("Tab5 history request ignored (entity not configured): %s", asked)
      return

    # Up to 30 days (720 h) in steps of up to a day: the panel graphs 1H by
    # the minute and 30D in three-hour steps (firmware b613).
    hours = _coerce_int(parsed.get("hours"), 24, 1, 720)
    period_minutes = _coerce_int(parsed.get("period_minutes"), 5, 1, 1440)
    points = _coerce_int(parsed.get("points"), int(hours * 60 / period_minutes), 1, 720)
    stat = str(parsed.get("stat") or "mean").strip().lower() or "mean"

    end = dt_util.utcnow()
    start = end - timedelta(hours=hours)

    def _coerce_float(raw: Any) -> Optional[float]:
      if raw is None:
        return None
      try:
        return float(raw)
      except (TypeError, ValueError):
        return None

    if stat not in {"mean", "min", "max", "last"}:
      stat = "mean"

    state = self.hass.states.get(entity_id)
    current_numeric = _coerce_float(state.state) if state else None
    state_unit = state.attributes.get("unit_of_measurement") if state else None

    def _empty_values_with_current() -> List[Optional[float]]:
      values: List[Optional[float]] = [None] * points
      if points > 0 and current_numeric is not None:
        values[-1] = round(current_numeric, 3)
      return values

    def _fetch_history_values() -> List[Optional[float]]:
      if points <= 0 or (state_changes_during_period is None and get_last_state_changes is None):
        return _empty_values_with_current()
      # Statistics when the sensor has them, otherwise paged state rows with
      # a cap (numeric_history.py): a busy sensor cannot make one request
      # load a week of raw rows at once.
      values, rows_read, complete = fetch_numeric_history_values(
        self.hass,
        entity_id,
        start,
        end,
        points,
        period_minutes,
        stat,
        state_changes_during_period=state_changes_during_period,
        get_last_state_changes=get_last_state_changes,
        statistics_during_period=statistics_during_period,
        get_metadata=get_statistics_metadata,
        get_display_unit=get_statistics_display_unit,
        state_unit=state_unit,
      )
      if not complete:
        _LOGGER.debug(
          "Tab5 history for %s limited to the newest %d rows", entity_id, rows_read
        )
      if not any(v is not None for v in values):
        return _empty_values_with_current()
      return values

    values = await get_instance(self.hass).async_add_executor_job(_fetch_history_values)
    numeric_points = sum(1 for v in values if v is not None)
    _LOGGER.debug("Tab5 history response for %s: %d/%d points", entity_id, numeric_points, len(values))
    response: Dict[str, Any] = {
      "entity_id": asked,
      "hours": hours,
      "period_minutes": period_minutes,
      "stat": stat,
      "values": values,
    }

    if state:
      unit = state.attributes.get("unit_of_measurement")
      if isinstance(unit, str) and unit.strip():
        response["unit"] = unit.strip()
      name = state.name
      if isinstance(name, str) and name.strip():
        response["name"] = name.strip()
      response["current"] = state.state

    if own_unit != state_unit and {own_unit, state_unit} <= TemperatureConverter.VALID_UNITS:
      # The panel shows its own sensor in Celsius; Home Assistant keeps it in
      # the unit of its settings.
      def in_own_unit(value: Optional[float]) -> Optional[float]:
        return None if value is None else round(TemperatureConverter.convert(value, state_unit, own_unit), 3)

      response["values"] = [in_own_unit(value) for value in values]
      response["unit"] = own_unit
      if current_numeric is not None:
        response["current"] = str(in_own_unit(current_numeric))

    await mqtt.async_publish(
      self.hass,
      self.history_response_topic,
      json.dumps(response, separators=(",", ":")),
      qos=0,
      retain=False,
    )

  async def _async_publish_energy_empty(self, period: str) -> None:
    """Answer an energy request that has no data (no Energy dashboard)."""
    await mqtt.async_publish(
      self.hass,
      self.energy_response_topic,
      json.dumps({"period": period, "entries": []}, separators=(",", ":")),
      qos=0,
      retain=False,
    )

  async def _async_run_gated(self, gate: RequestGate, kind: str, handler, msg: ReceiveMessage) -> None:
    """Bound a panel request before it reaches Home Assistant.

    Any MQTT client can publish on a panel's request topics (the direct link
    authenticates its sessions; MQTT does not).
    """
    # The panel never retains a request; a retained one would run again after
    # every Home Assistant restart.
    if getattr(msg, "retain", False):
      return
    if not await gate.acquire():
      if self._secure_log_due(f"{kind}_limited", 60.0):
        _LOGGER.warning(
          "Tab5 %s requests for %s are arriving too fast; extra requests are ignored",
          kind,
          self.device_id or self.base_topic,
        )
      return
    try:
      await handler(msg)
    finally:
      gate.release()

  async def _async_on_refresh_request(self, msg: ReceiveMessage) -> None:
    await self._async_run_gated(self._refresh_gate, "refresh", self._async_handle_request, msg)

  async def _async_on_time_request(self, msg: ReceiveMessage) -> None:
    """The time for a panel that reaches no time server (panel_clock.py)."""
    answer = self._panel_clock.answer(bool(msg.retain))
    if answer is not None:
      await mqtt.async_publish(
        self.hass, f"{CONFIG_TOPIC_ROOT}/{self.device_id}/{TIME_RESPONSE_SUFFIX}", answer, qos=0, retain=False)

  async def _async_on_energy_request(self, msg: ReceiveMessage) -> None:
    await self._async_run_gated(self._energy_gate, "energy", self._async_handle_energy_request, msg)

  async def _async_on_weather_request(self, msg: ReceiveMessage) -> None:
    await self._async_run_gated(self._weather_gate, "weather", self._async_handle_weather_request, msg)

  async def _async_handle_energy_request(self, msg: ReceiveMessage) -> None:
    """Handle energy statistics requests from the Tab5 display."""
    if not self.energy_response_topic:
      return

    parsed = _try_parse_json(msg.payload)
    if not isinstance(parsed, dict):
      parsed = {}

    period = str(parsed.get("period") or "day").strip().lower()
    if period not in {"day", "week", "month", "year"}:
      period = "day"
    # The panel's first day of the week (tm_wday: 0 Sunday, 1 Monday, 6
    # Saturday): with it the week runs from that day like the calendar's
    # weeks; firmware without it gets the last seven days as before.
    week_start = parsed.get("week_start")
    if isinstance(week_start, bool) or not isinstance(week_start, int) or not 0 <= week_start <= 6:
      week_start = None

    # Without data the panel still gets an answer: every firmware stops
    # waiting on any response, while a missing one made it ask again every
    # 15 seconds and logged this warning each time. Log it once an hour.
    if async_get_energy_manager is None:
      if self._secure_log_due("energy_unavailable", ENERGY_UNAVAILABLE_LOG_S):
        _LOGGER.warning("Tab5 energy request ignored (energy component not available)")
      await self._async_publish_energy_empty(period)
      return
    if statistics_during_period is None:
      if self._secure_log_due("energy_unavailable", ENERGY_UNAVAILABLE_LOG_S):
        _LOGGER.warning("Tab5 energy request ignored (statistics_during_period not available)")
      await self._async_publish_energy_empty(period)
      return

    try:
      manager = await async_get_energy_manager(self.hass)
    except Exception:
      _LOGGER.exception("Tab5 failed to load energy manager")
      return
    prefs = _energy_prefs_as_before(manager.data)
    if not prefs:
      if self._secure_log_due("energy_unconfigured", ENERGY_UNAVAILABLE_LOG_S):
        _LOGGER.warning("Tab5 energy request ignored (no energy preferences configured)")
      await self._async_publish_energy_empty(period)
      return

    sources = prefs.get("energy_sources") or []
    devices = prefs.get("device_consumption") or []
    devices_water = prefs.get("device_consumption_water") or []
    energy_runtime = self.hass.data.get("energy") or {}
    cost_sensors = energy_runtime.get("cost_sensors") or {}

    def _cost_stat(configured_cost: Any, energy_stat: str | None) -> str | None:
      if isinstance(configured_cost, str) and configured_cost.strip():
        return configured_cost.strip()
      if isinstance(energy_stat, str) and energy_stat.strip():
        mapped = cost_sensors.get(energy_stat.strip())
        if isinstance(mapped, str) and mapped.strip():
          return mapped.strip()
      return None

    def _price_fields(config: dict[str, Any], export: bool = False) -> dict[str, Any]:
      price_entity_key = "entity_energy_price_export" if export else "entity_energy_price"
      number_price_key = "number_energy_price_export" if export else "number_energy_price"
      return {
        "price_entity": config.get(price_entity_key) or config.get("entity_energy_price"),
        "number_energy_price": (
          config.get(number_price_key)
          if config.get(number_price_key) is not None
          else config.get("number_energy_price")
        ),
      }

    # Build list of statistic IDs grouped by category with sign.
    entries: list[dict[str, Any]] = []
    for source in sources:
      src_type = source.get("type")
      if src_type == "solar":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          entries.append({"stat_id": stat_id, "category": "solar", "sign": 1})

      elif src_type == "grid":
        if "stat_energy_from" in source:
          stat_id = source.get("stat_energy_from")
          if stat_id:
            entries.append({
              "stat_id": stat_id, "category": "grid", "sign": 1,
              "stat_cost": _cost_stat(source.get("stat_cost"), stat_id),
              **_price_fields(source),
            })
          stat_id_to = source.get("stat_energy_to")
          if stat_id_to:
            entries.append({
              "stat_id": stat_id_to, "category": "grid", "sign": -1,
              "stat_cost": _cost_stat(source.get("stat_compensation"), stat_id_to),
              **_price_fields(source, export=True),
            })
        for flow in source.get("flow_from") or []:
          stat_id = flow.get("stat_energy_from")
          if stat_id:
            entries.append({
              "stat_id": stat_id, "category": "grid", "sign": 1,
              "stat_cost": _cost_stat(flow.get("stat_cost"), stat_id),
              **_price_fields(flow),
            })
        for flow in source.get("flow_to") or []:
          stat_id = flow.get("stat_energy_to")
          if stat_id:
            entries.append({
              "stat_id": stat_id, "category": "grid", "sign": -1,
              "stat_cost": _cost_stat(flow.get("stat_compensation"), stat_id),
              **_price_fields(flow),
            })

      elif src_type == "battery":
        for key, sign in [("stat_energy_from", 1), ("stat_energy_to", -1)]:
          stat_id = source.get(key)
          if stat_id:
            entries.append({"stat_id": stat_id, "category": "battery", "sign": sign})

      elif src_type == "gas":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          entries.append({
            "stat_id": stat_id, "category": "gas", "sign": 1,
            "stat_cost": _cost_stat(source.get("stat_cost"), stat_id),
            **_price_fields(source),
          })

      elif src_type == "water":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          entries.append({
            "stat_id": stat_id, "category": "water", "sign": 1,
            "stat_cost": _cost_stat(source.get("stat_cost"), stat_id),
            **_price_fields(source),
          })

    for dev in devices:
      stat_id = dev.get("stat_consumption")
      if stat_id:
        entries.append({
          "stat_id": stat_id, "category": "device", "sign": 1,
          "device_name": dev.get("name"),
        })

    for dev in devices_water:
      stat_id = dev.get("stat_consumption")
      if stat_id:
        entries.append({
          "stat_id": stat_id, "category": "device_water", "sign": 1,
          "device_name": dev.get("name"),
        })

    if not entries:
      if self._secure_log_due("energy_unconfigured", ENERGY_UNAVAILABLE_LOG_S):
        _LOGGER.warning("Tab5 energy request: no statistic IDs found in energy config")
      await self._async_publish_energy_empty(period)
      return

    # Like every entity (entity_search.served_lists): without a Web Admin
    # password on the panel only the categories released under Energy
    # Dashboard; the totals and the consumption follow from these.
    if not self._panel_secured():
      released = self._energy_categories()
      entries = [entry for entry in entries if entry["category"] in released]
      if not entries:
        await self._async_publish_energy_empty(period)
        return

    all_stat_ids = {e["stat_id"] for e in entries}
    # Also fetch cost statistic IDs
    cost_stat_ids: set[str] = set()
    for e in entries:
      if e.get("stat_cost"):
        cost_stat_ids.add(e["stat_cost"])
        all_stat_ids.add(e["stat_cost"])

    # Determine time range: today by the hour, the week and the month by the
    # day, the year by the month, each from its start up to now.
    now = dt_util.now()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day":
      start = midnight
      stat_period = "hour"
    elif period == "week" and week_start is not None:
      weekday = (now.weekday() + 1) % 7  # Python counts from Monday, tm_wday from Sunday
      start = midnight - timedelta(days=(weekday - week_start) % 7)
      stat_period = "day"
    elif period == "week":
      start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
      stat_period = "day"
    elif period == "month":
      start = midnight.replace(day=1)
      stat_period = "day"
    else:  # year
      start = midnight.replace(month=1, day=1)
      stat_period = "month"
    start_utc = dt_util.as_utc(start)
    end_utc = dt_util.as_utc(now)

    def _row_start(row: dict[str, Any]) -> datetime | None:
      value = row.get("start")
      if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, start.tzinfo)
      if isinstance(value, datetime):
        return value
      return None

    # The year's closed months do not change any more: they are kept and only
    # the running month is read again (user 2026-12-16: Year took a second on
    # every request, five the first time, the other periods a tenth). A new
    # month, another set of sources and ENERGY_YEAR_KEEP_S read them again.
    month_start_utc = dt_util.as_utc(midnight.replace(day=1))
    year_key = (start_utc, month_start_utc, frozenset(all_stat_ids))

    def _fetch_year_statistics() -> dict[str, list[dict[str, Any]]]:
      kept = getattr(self, "_energy_year_kept", None)
      if kept and kept["key"] == year_key and monotonic() - kept["at"] < ENERGY_YEAR_KEEP_S:
        closed = kept["rows"]
      else:
        closed = {}
        if month_start_utc > start_utc:
          # The Recorder rounds a month's end up to the month's own end: asked
          # up to the first of the running month it gave that one as well, and
          # the year had it twice (GalusPeres/HomeTiles#205).
          closed_end_utc = month_start_utc - timedelta(seconds=1)
          closed = statistics_during_period(
            self.hass, start_utc, closed_end_utc, all_stat_ids, "month", None, {"change", "sum"},
          ) or {}
        self._energy_year_kept = {"key": year_key, "at": monotonic(), "rows": closed}
      running = statistics_during_period(
        self.hass, month_start_utc, end_utc, all_stat_ids, "month", None, {"change", "sum"},
      ) or {}
      return {
        stat_id: list(closed.get(stat_id, [])) + list(running.get(stat_id, []))
        for stat_id in all_stat_ids
        if stat_id in closed or stat_id in running
      }

    def _fetch_energy_statistics() -> dict[str, list[dict[str, Any]]]:
      if stat_period == "month":
        return _fetch_year_statistics()
      stats = statistics_during_period(
        self.hass,
        start_utc,
        end_utc,
        all_stat_ids,
        stat_period,
        None,
        {"change", "sum"},
      )
      if stat_period != "hour":
        return stats
      # Today by the hour: the Recorder writes an hour's statistics only once
      # the hour is over, so the running hour (and an hour not compiled yet)
      # comes from the 5-minute statistics after each source's newest hour;
      # _aligned adds them into their hour's bar, and the panel's tile follows
      # every five minutes (user 2026-10-30: the bars stood still). The same
      # join as numeric_history's.
      stats = {stat_id: list(rows) for stat_id, rows in (stats or {}).items()}
      covered: dict[str, datetime] = {}
      for stat_id in all_stat_ids:
        newest = start_utc
        for row in stats.get(stat_id, []):
          row_start = _row_start(row)
          if row_start is not None and row_start + timedelta(hours=1) > newest:
            newest = row_start + timedelta(hours=1)
        covered[stat_id] = newest
      short_start = min(covered.values(), default=end_utc)
      if short_start >= end_utc:
        return stats
      short = statistics_during_period(
        self.hass,
        short_start,
        end_utc,
        all_stat_ids,
        "5minute",
        None,
        {"change", "sum"},
      )
      for stat_id, rows in (short or {}).items():
        after = covered.get(stat_id, short_start)
        stats.setdefault(stat_id, []).extend(
          row for row in rows if (_row_start(row) or after) >= after
        )
      return stats

    try:
      stats = await get_instance(self.hass).async_add_executor_job(
        _fetch_energy_statistics
      )
    except Exception:
      _LOGGER.exception("Tab5 energy: failed to fetch statistics")
      stats = {}

    currency = self.hass.config.currency or "EUR"

    def _as_float(value: Any) -> float | None:
      if value is None:
        return None
      if isinstance(value, str):
        value = value.strip().replace(",", ".")
        if not value:
          return None
      try:
        return float(value)
      except (TypeError, ValueError):
        return None

    def _apply_stat_sign(value: float, sign: int) -> float:
      if sign < 0 and value > 0:
        return -value
      return value

    def _changes_from_statistics(
      rows: list[dict[str, Any]], precision: int
    ) -> tuple[list[float | None], float]:
      changes: list[float | None] = []
      total = 0.0
      previous_sum: float | None = None

      for row in rows:
        current_sum = _as_float(row.get("sum"))
        change = _as_float(row.get("change"))

        if change is None and current_sum is not None and previous_sum is not None:
          change = current_sum - previous_sum

        if current_sum is not None:
          previous_sum = current_sum

        if change is None:
          changes.append(None)
          continue

        if abs(change) < 1e-9:
          change = 0.0
        changes.append(round(change, precision))
        total += change

      return changes, total

    def _price_for_entry(entry: dict[str, Any]) -> float | None:
      fixed_price = _as_float(entry.get("number_energy_price"))
      if fixed_price is not None:
        return fixed_price

      price_entity = entry.get("price_entity")
      if not isinstance(price_entity, str) or not price_entity.strip():
        return None
      state = self.hass.states.get(price_entity.strip())
      if not state:
        return None
      return _as_float(state.state)

    def _cost_from_energy_changes(
      changes: list[float | None], price: float
    ) -> tuple[list[float | None], float]:
      cost_changes: list[float | None] = []
      cost_total = 0.0

      for change in changes:
        if change is None:
          cost_changes.append(None)
          continue
        cost = abs(change) * price
        if abs(cost) < 1e-9:
          cost = 0.0
        cost_changes.append(round(cost, 4))
        cost_total += cost

      return cost_changes, cost_total

    def _has_numeric_change(changes: list[float | None]) -> bool:
      return any(change is not None for change in changes)

    def _slot_of(row: dict[str, Any]) -> int | None:
      """The bar of a statistics row, counted from `start`: its local hour of
      the day, its day or its month. None for a row without a start."""
      row_start = row.get("start")
      if row_start is None:
        return None
      if isinstance(row_start, (int, float)):
        local = datetime.fromtimestamp(row_start, start.tzinfo)
      elif isinstance(row_start, datetime):
        local = row_start.astimezone(start.tzinfo)
      else:
        return None
      if stat_period == "hour":
        # The clock hour: the hour repeated when the clocks go back adds to
        # its bar, the hour skipped in spring stays empty.
        return local.hour if local.date() == start.date() else -1
      if stat_period == "day":
        return (local.date() - start.date()).days
      return (local.year - start.year) * 12 + local.month - start.month

    def _aligned(rows: list[dict[str, Any]], changes: list[float | None],
                 precision: int) -> list[float | None]:
      """Each change in its own bar. A period the statistics lack (a sensor
      added in March, a gap) stays empty instead of moving the later bars
      forward; rows without a start keep their order."""
      slots: dict[int, float | None] = {}
      for row, change in zip(rows, changes):
        slot = _slot_of(row)
        if slot is None:
          return changes
        if not 0 <= slot < 32:
          continue
        if change is None:
          slots.setdefault(slot, None)
        else:
          slots[slot] = round((slots.get(slot) or 0.0) + change, precision)
      if not slots:
        return []
      return [slots.get(slot) for slot in range(max(slots) + 1)]

    # Build response per entry
    result_entries: list[dict[str, Any]] = []
    for entry in entries:
      stat_id = entry["stat_id"]
      stat_data = stats.get(stat_id, [])
      changes, total = _changes_from_statistics(stat_data, 3)
      changes = _aligned(stat_data, changes, 3)

      state = self.hass.states.get(stat_id)
      name = entry.get("device_name") or (
        state.attributes.get("friendly_name") if state else None
      )
      unit = state.attributes.get("unit_of_measurement") if state else None

      signed_total = round(_apply_stat_sign(total, entry["sign"]), 3)

      result_entry: dict[str, Any] = {
        "id": stat_id,
        "category": entry["category"],
        "sign": entry["sign"],
        "values": changes,
        "total": signed_total,
      }
      if name:
        result_entry["name"] = name
      if unit:
        result_entry["unit"] = unit
      result_entries.append(result_entry)

      # Create separate cost entry if cost data exists
      cost_stat = entry.get("stat_cost")
      cost_changes: list[float | None] | None = None
      cost_total = 0.0

      if cost_stat and (cost_rows := stats.get(cost_stat)):
        cost_changes, cost_total = _changes_from_statistics(cost_rows, 4)
        cost_changes = _aligned(cost_rows, cost_changes, 4)
        if not _has_numeric_change(cost_changes):
          cost_changes = None
          cost_total = 0.0

      if cost_changes is None and (price := _price_for_entry(entry)) is not None:
        cost_changes, cost_total = _cost_from_energy_changes(changes, price)

      if cost_changes is not None:
        cost_entry: dict[str, Any] = {
          "id": f"{stat_id}_cost",
          "category": entry["category"],
          "sign": entry["sign"],
          "values": cost_changes,
          "total": round(_apply_stat_sign(cost_total, entry["sign"]), 2),
          "unit": currency,
          "is_cost": True,
        }
        if name:
          cost_entry["name"] = f"{name} ({currency})"
        result_entries.append(cost_entry)

    # Build total entries per category with multiple members
    # Separate kWh entries and cost entries for independent totals
    category_names = {
      "solar": "PV gesamt",
      "grid": "Netz gesamt",
      "battery": "Batterie gesamt",
      "gas": "Gas gesamt",
      "water": "Wasser gesamt",
      "device": "Geräte gesamt",
      "device_water": "Wassergeräte gesamt",
    }
    kwh_entries = [e for e in result_entries if not e.get("is_cost")]
    cost_entries = [e for e in result_entries if e.get("is_cost")]

    for group, is_cost in [(kwh_entries, False), (cost_entries, True)]:
      cat_groups: dict[str, list[dict[str, Any]]] = {}
      for e in group:
        cat_groups.setdefault(e["category"], []).append(e)

      for cat, members in cat_groups.items():
        if len(members) < 2:
          continue
        max_len = max(len(m["values"]) for m in members)
        sum_values: list[float | None] = []
        for i in range(max_len):
          slot_sum: float | None = None
          for m in members:
            v = m["values"][i] if i < len(m["values"]) else None
            if v is not None:
              s = _apply_stat_sign(v, m["sign"])
              slot_sum = (slot_sum or 0.0) + s
          if slot_sum is not None:
            sum_values.append(round(slot_sum, 4 if is_cost else 3))
          else:
            sum_values.append(None)

        total_sum = round(sum(m["total"] for m in members), 2 if is_cost else 3)
        base_name = category_names.get(cat, f"{cat} gesamt")

        total_entry: dict[str, Any] = {
          "id": f"{cat}_total" + ("_cost" if is_cost else ""),
          "category": cat,
          "sign": 1,
          "name": f"{base_name} ({currency})" if is_cost else base_name,
          "values": sum_values,
          "total": total_sum,
          "is_total": True,
        }
        if is_cost:
          total_entry["unit"] = currency
          total_entry["is_cost"] = True
        elif members[0].get("unit"):
          total_entry["unit"] = members[0]["unit"]

        result_entries.append(total_entry)

    # Build "Gesamtverbrauch" and "Nicht erfasster Verbrauch"
    electricity_cats = {"solar", "grid", "battery"}
    elec_kwh = [e for e in result_entries
                if e["category"] in electricity_cats
                and not e.get("is_total") and not e.get("is_cost")]
    if elec_kwh:
      max_len = max(len(e["values"]) for e in elec_kwh)
      consumption_values: list[float | None] = []
      for i in range(max_len):
        slot_sum: float | None = None
        for e in elec_kwh:
          v = e["values"][i] if i < len(e["values"]) else None
          if v is not None:
            slot_sum = (slot_sum or 0.0) + _apply_stat_sign(v, e["sign"])
        if slot_sum is not None:
          consumption_values.append(round(slot_sum, 3))
        else:
          consumption_values.append(None)
      consumption_total = round(sum(e["total"] for e in elec_kwh), 3)

      result_entries.append({
        "id": "consumption_total",
        "category": "consumption",
        "sign": 1,
        "name": "Gesamtverbrauch",
        "unit": "kWh",
        "values": consumption_values,
        "total": consumption_total,
        "is_total": True,
      })

      # "Nicht erfasster Verbrauch" = Gesamtverbrauch - Geräte
      device_kwh = [e for e in result_entries
                    if e["category"] == "device"
                    and not e.get("is_total") and not e.get("is_cost")]
      if device_kwh:
        device_sum = sum(e["total"] for e in device_kwh)
        dev_max = max(len(e["values"]) for e in device_kwh)
        untracked_values: list[float | None] = []
        for i in range(max_len):
          cv = consumption_values[i] if i < len(consumption_values) else None
          dv_sum = 0.0
          has_dev = False
          for e in device_kwh:
            v = e["values"][i] if i < len(e["values"]) else None
            if v is not None:
              dv_sum += v
              has_dev = True
          if cv is not None:
            untracked_values.append(round(cv - (dv_sum if has_dev else 0.0), 3))
          else:
            untracked_values.append(None)

        result_entries.append({
          "id": "consumption_untracked",
          "category": "consumption",
          "sign": 1,
          "name": "Nicht erfasster Verbrauch",
          "unit": "kWh",
          "values": untracked_values,
          "total": round(consumption_total - device_sum, 3),
          "is_total": True,
        })

    response: dict[str, Any] = {
      "period": period,
      "stat_period": stat_period,
      "start": start.isoformat(),
      "entries": result_entries,
    }

    await mqtt.async_publish(
      self.hass,
      self.energy_response_topic,
      json.dumps(response, separators=(",", ":")),
      qos=0,
      retain=False,
    )
    cost_entries_count = sum(1 for e in result_entries if e.get("is_cost"))
    cost_entries_with_values = sum(
      1 for e in result_entries
      if e.get("is_cost") and any(v is not None for v in e.get("values", []))
    )
    _LOGGER.debug(
      "Tab5 energy response: period=%s entries=%d cost_entries=%d cost_entries_with_values=%d",
      period,
      len(result_entries),
      cost_entries_count,
      cost_entries_with_values,
    )

  async def _async_handle_weather_request(self, msg: ReceiveMessage) -> None:
    """Handle explicit weather refresh requests from the Tab5 popup."""
    parsed = _try_parse_json(msg.payload)
    entity_id = ""
    if isinstance(parsed, dict):
      entity_id = str(parsed.get("entity_id") or "").strip()

    if entity_id:
      if not _is_weather_entity(entity_id):
        _LOGGER.debug("Tab5 weather request ignored for non-weather entity %s", entity_id)
        return
      if entity_id not in self.weathers:
        _LOGGER.debug("Tab5 weather request ignored for unconfigured entity %s", entity_id)
        return
      state = self.hass.states.get(entity_id)
      if not state:
        _LOGGER.debug("Tab5 weather request ignored for missing entity %s", entity_id)
        return
      await self._async_publish_weather_state(entity_id, state, retain=True)
      return

    for weather_entity in self.weathers:
      state = self.hass.states.get(weather_entity)
      if not state:
        continue
      await self._async_publish_weather_state(weather_entity, state, retain=True)

  async def _async_handle_scene_command(self, msg: ReceiveMessage) -> None:
    """Run a configured scene/script or press a configured button."""
    if getattr(msg, "retain", False):
      return
    payload = msg.payload.strip()
    if not payload:
      return
    entity_id = resolve_action_entity(payload, self.scene_map)
    call = build_action_service_call(
      payload, self.scene_map, self.hass.states.get(entity_id) if entity_id else None,
    )
    if not call:
      _LOGGER.debug("Ignoring unsupported or unavailable HomeTiles action: %s", payload)
      return
    domain, service, service_data = call
    await self.hass.services.async_call(
      domain, service, service_data, blocking=False,
    )

  async def _async_handle_light_command(self, msg: ReceiveMessage) -> None:
    """Execute light commands originating from the Tab5."""
    payload = msg.payload.strip()
    if not payload:
      return

    entity_id = None
    command = None
    service_data: Dict[str, Any] = {}

    parsed = _try_parse_json(payload)
    if isinstance(parsed, dict):
      entity_id = parsed.get("entity_id") or parsed.get("entity")
      if entity_id is not None:
        entity_id = str(entity_id).strip()
      command = _normalise_command(parsed.get("state") or parsed.get("command"))
      service_data = _extract_light_service_data(parsed)
    elif isinstance(parsed, str):
      payload = parsed.strip()

    if command is None:
      parsed_entity, parsed_command = _parse_simple_command(payload)
      if entity_id is None:
        entity_id = parsed_entity
      if command is None:
        command = parsed_command

    entity_id = self._resolve_target_entity(entity_id, self.lights)
    if not entity_id:
      _LOGGER.warning("Unhandled light command from Tab5 (unknown entity): %s", msg.payload)
      return

    if command is None:
      if service_data:
        command = "on"
      else:
        _LOGGER.warning("Unhandled light command from Tab5 (missing state): %s", msg.payload)
        return

    command = _normalise_command(command)
    if not command:
      _LOGGER.warning("Unhandled light command from Tab5: %s", msg.payload)
      return

    if command == "toggle":
      service = "toggle"
      service_payload = {"entity_id": entity_id}
    elif command == "off":
      service = "turn_off"
      service_payload = {"entity_id": entity_id}
      if "transition" in service_data:
        service_payload["transition"] = service_data["transition"]
    else:
      service = "turn_on"
      service_payload = {"entity_id": entity_id}
      service_payload.update(service_data)

    await self.hass.services.async_call(
      "light",
      service,
      service_payload,
      blocking=False,
    )

  async def _async_handle_switch_command(self, msg: ReceiveMessage) -> None:
    """Execute on/off commands for configured switch-compatible entities."""
    if getattr(msg, "retain", False):
      return
    payload = msg.payload.strip()
    if not payload:
      return

    entity_id = None
    command = None

    parsed = _try_parse_json(payload)
    if isinstance(parsed, dict):
      entity_id = parsed.get("entity_id") or parsed.get("entity")
      if entity_id is not None:
        entity_id = str(entity_id).strip()
      command = _normalise_command(parsed.get("state") or parsed.get("command"))
    elif isinstance(parsed, str):
      payload = parsed.strip()

    if command is None:
      parsed_entity, parsed_command = _parse_simple_command(payload)
      if entity_id is None:
        entity_id = parsed_entity
      if command is None:
        command = parsed_command

    entity_id = resolve_control_entity(entity_id, self.switches)
    if not entity_id:
      _LOGGER.warning("Unhandled switch command from Tab5 (unknown entity): %s", msg.payload)
      return

    command = _normalise_command(command)
    if not command:
      _LOGGER.warning("Unhandled switch command from Tab5: %s", msg.payload)
      return

    call = build_switch_service_call(
      entity_id, command, self.switches, self.hass.states.get(entity_id),
    )
    if not call:
      _LOGGER.debug("Ignoring unsupported or unavailable HomeTiles switch: %s", entity_id)
      return
    domain, service, service_data = call
    await self.hass.services.async_call(
      domain, service, service_data, blocking=False,
    )

  async def _async_handle_climate_command(self, msg: ReceiveMessage) -> None:
    """Execute climate commands originating from a HomeTiles popup."""
    parsed = _try_parse_json(msg.payload.strip())
    if not isinstance(parsed, dict):
      _LOGGER.warning("Unhandled climate command from HomeTiles: %s", msg.payload)
      return

    raw_entity = parsed.get("entity_id") or parsed.get("entity")
    entity_id = str(raw_entity).strip() if raw_entity is not None else None
    entity_id = self._resolve_target_entity(entity_id, self.climates)
    if not entity_id:
      _LOGGER.warning(
        "Unhandled climate command from HomeTiles (unknown entity): %s",
        msg.payload,
      )
      return

    state = self.hass.states.get(entity_id)
    attributes = state.attributes if state is not None else {}
    try:
      service, command_data = build_climate_service_call(parsed, attributes)
    except ValueError as err:
      _LOGGER.warning("Climate command rejected (%s): %s", err, msg.payload)
      return
    service_data: Dict[str, Any] = {"entity_id": entity_id, **command_data}

    await self.hass.services.async_call(
      "climate",
      service,
      service_data,
      blocking=False,
    )

  async def _async_handle_cover_command(self, msg: ReceiveMessage) -> None:
    """Execute cover and cover-tilt commands originating from HomeTiles."""
    parsed = _try_parse_json(msg.payload.strip())
    if not isinstance(parsed, dict):
      _LOGGER.warning("Unhandled cover command from HomeTiles: %s", msg.payload)
      return

    raw_entity = parsed.get("entity_id") or parsed.get("entity")
    requested_entity = str(raw_entity).strip() if raw_entity is not None else ""
    if requested_entity:
      entity_id = requested_entity if requested_entity in self.covers else None
    else:
      entity_id = self.covers[0] if len(self.covers) == 1 else None
    if not entity_id or not entity_id.startswith("cover."):
      _LOGGER.warning(
        "Unhandled cover command from HomeTiles (unknown entity): %s",
        msg.payload,
      )
      return

    command = normalise_cover_command(
      parsed.get("command")
      or parsed.get("service")
      or parsed.get("action")
      or parsed.get("state")
    )
    if command is None:
      if parsed.get("tilt_position") is not None:
        command = "set_cover_tilt_position"
      elif parsed.get("position") is not None:
        command = "set_cover_position"
    if command is None:
      _LOGGER.warning("Cover command is missing a supported action: %s", msg.payload)
      return

    state = self.hass.states.get(entity_id)
    attributes = state.attributes if state is not None else {}
    if "supported_features" in attributes and not cover_command_supported(
      command, attributes.get("supported_features")
    ):
      _LOGGER.warning(
        "Cover command %s is not supported by %s",
        command,
        entity_id,
      )
      return

    service_data: Dict[str, Any] = {"entity_id": entity_id}
    if command == "set_cover_position":
      position = parse_cover_position(parsed.get("position"))
      if position is None:
        _LOGGER.warning("Cover position must be an integer from 0 to 100: %s", msg.payload)
        return
      service_data["position"] = position
    elif command == "set_cover_tilt_position":
      tilt_position = parse_cover_position(parsed.get("tilt_position"))
      if tilt_position is None:
        _LOGGER.warning("Cover tilt position must be an integer from 0 to 100: %s", msg.payload)
        return
      service_data["tilt_position"] = tilt_position

    await self.hass.services.async_call(
      "cover",
      command,
      service_data,
      blocking=False,
    )

  def _is_local_camera_self_loop(self, entity_id: str) -> bool:
    """Return whether the panel asked to stream its own built-in camera."""
    registry_entry = er.async_get(self.hass).async_get(entity_id)
    return is_local_camera_self_loop(registry_entry, DOMAIN, self.entry.entry_id)

  def _history_of(self, entity_id: Optional[str]) -> Any:
    """The history behind a camera: only the Bridge's own cameras have one."""
    sources = self._camera_sources()
    return sources.source(source_id_of(entity_id)) if sources is not None else None

  async def _async_pick_camera_frame(self, parsed: Dict[str, Any], entity_id: Optional[str], manager: Any) -> None:
    """The panel's time bar: the frame of this time, 0 for the newest. The
    panel knows the times, so nothing is answered; a frame that is gone
    meanwhile leaves the picture as it is."""
    when = parsed.get("time")
    if isinstance(when, bool) or not isinstance(when, int) or when < 0:
      _LOGGER.warning("HomeTiles camera: invalid frame time from %s", self.base_topic)
      return
    history = self._history_of(entity_id)
    if history is None or manager is None or not self.device_id:
      return
    frame = await history.async_frame_at(when) if when else None
    if when and frame is None:
      return
    manager.pick_frame(self.device_id, entity_id, frame)

  async def _async_publish_source_status(self) -> None:
    """Which webcam addresses have no picture, for the panel's Web Admin."""
    sources = self._camera_sources()
    if sources is None:
      return
    status = sources.status_of(str(entry_device_id(self.entry)))
    if status != self._source_status:
      if await self._async_publish_sealed_data("sources", json.dumps({"src": status}, separators=(",", ":"))):
        self._source_status = status

  @callback
  def on_camera_source_changed(self, source_id: str) -> None:
    """New frames while this panel's popup shows the camera: its time bar follows."""
    self.hass.async_create_task(self._async_publish_source_status())
    entity_id = self._camera_history_entity
    if entity_id != source_entity_id(source_id):
      return
    history = self._history_of(entity_id)
    if history is None:
      return
    self.hass.async_create_task(self._async_publish_camera_status({
      "status": "frames",
      "entity_id": entity_id,
      **frames_payload(history.times()),
      "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
    }))

  async def _async_handle_camera_command(self, msg: ReceiveMessage) -> None:
    """Create or stop the short-lived JPEG-frame stream used by the popup."""
    parsed = _try_parse_json(msg.payload.strip())
    if not isinstance(parsed, dict):
      _LOGGER.warning("Unhandled camera command from HomeTiles: %s", msg.payload)
      return

    command = str(parsed.get("command") or "open").strip().lower()
    raw_entity = parsed.get("entity_id") or parsed.get("entity")
    requested_entity = str(raw_entity).strip() if raw_entity is not None else None
    # An image entity's popup plays like a still camera.
    entity_id = self._resolve_target_entity(requested_entity, self.cameras + list(getattr(self, "images", [])))
    manager = self.hass.data.get(DOMAIN, {}).get("camera_stream_manager")

    if command in ("close", "stop"):
      self._camera_history_entity = None
      self._finish_camera_sound()
      if manager and self.device_id:
        await manager.async_stop_device(self.device_id)
      await self._async_publish_camera_status({
        "status": "stopped",
        "entity_id": entity_id or requested_entity or "",
        "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
      })
      return

    if command == "frame":
      await self._async_pick_camera_frame(parsed, entity_id, manager)
      return

    if command == "open" and entity_id and self._is_local_camera_self_loop(entity_id):
      _LOGGER.warning(
        "HomeTiles camera stream refused for %s: it is this panel's own camera",
        entity_id,
      )
      await self._async_publish_camera_status({
        "status": "error",
        "entity_id": entity_id,
        "error": "camera_self_loop",
        "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
      })
      return

    if command != "open" or not entity_id or manager is None or not self.device_id:
      await self._async_publish_camera_status({
        "status": "error",
        "entity_id": requested_entity or "",
        "error": "unknown_camera",
        "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
      })
      return

    try:
      if str(parsed.get("transport") or "").strip() != CAMERA_STREAM_TRANSPORT:
        raise ValueError("camera_invalid_stream_request")
      session = await manager.async_create_session(
        self.device_id,
        entity_id,
        parsed.get("width", CAMERA_STREAM_WIDTH),
        parsed.get("height", CAMERA_STREAM_HEIGHT),
        parsed.get("fps", CAMERA_STREAM_FPS),
        parsed.get("view"),
        parsed.get("rotate", 0),
        parsed.get("fit"),
        parsed.get("window"),
        parsed.get("chunk"),
        parsed.get("quality"),
        parsed.get("box"),
        parsed.get("also"),
        parsed.get("still"),
      )

      async def _async_notify_panel_end(stopped_entity: str = entity_id) -> None:
        # The camera's panel ended the live view: this popup shows "stopped".
        await self._async_publish_camera_status({
          "status": "stopped",
          "entity_id": stopped_entity,
          "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
        })

      session.on_panel_end = _async_notify_panel_end
      _LOGGER.info(
        "HomeTiles camera session ready (%s, mode=%s, %dx%d@%d, view=%s, rotate=%d, fit=%s, window=%d, jpeg_q=%s)",
        entity_id,
        "image" if session.source is None else "stream",
        session.width,
        session.height,
        session.fps,
        session.view,
        session.rotate,
        session.fit,
        session.window,
        session.jpeg_quality if session.jpeg_quality is not None else "default",
      )
      if self._device_ip:
        source_ip = await ha_network.async_get_source_ip(
          self.hass,
          target_ip=self._device_ip,
        )
      else:
        source_ip = await ha_network.async_get_source_ip(self.hass)
      source_ip = advertised_host(source_ip, self._advertise_host)
      stream_url = manager.stream_url(source_ip, session.token)
      _LOGGER.info(
        "HomeTiles camera LAN endpoint ready (host=%s, port=%d, panel=%s)",
        source_ip,
        manager.tcp_port,
        self._device_ip or "unknown",
      )
      response_payload = {
        "status": "ready",
        "entity_id": entity_id,
        "url": stream_url,
        "codec": "jpeg",
        "transport": CAMERA_STREAM_TRANSPORT,
        "framing": CAMERA_STREAM_FRAMING,
        "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
        "width": session.width,
        "height": session.height,
        "fps": session.fps,
        "view": session.view,
        "window": session.window,
        "chunk": session.chunk_bytes,
      }
      if session.view == "full":
        response_payload["rotate"] = session.rotate
        response_payload["fit"] = session.fit
      if session.jpeg_quality is not None:
        response_payload["quality"] = session.jpeg_quality
      response_payload["kind"] = "live" if session.source or session.live is not None else "still"
      history = self._history_of(entity_id)
      session.has_history = history is not None
      self._camera_history_entity = entity_id if history is not None else None
      if history is not None:
        response_payload["history"] = True
        response_payload.update(frames_payload(history.times()))
        self._camera_sources().prepare_panel(str(entry_device_id(self.entry)))
      if parsed.get("audio") == AUDIO_STREAM_TRANSPORT and session.source:
        self._start_camera_sound(entity_id, session.source)
      elif self._camera_sound_session() is not None:
        self._finish_camera_sound()
    except Exception as err:
      _LOGGER.warning("HomeTiles camera stream setup failed for %s: %s", entity_id, err)
      error_code = str(err)
      if error_code not in {
        "camera_has_no_stream_source",
        "camera_image_unavailable",
        "home_assistant_url_unavailable",
        "camera_tcp_server_unavailable",
        "camera_invalid_stream_request",
      }:
        error_code = "camera_setup_failed"
      response_payload = {
        "status": "error",
        "entity_id": entity_id,
        "error": error_code,
        "protocol_version": CAMERA_BRIDGE_PROTOCOL_VERSION,
      }

    await self._async_publish_camera_status(response_payload)

  async def _async_handle_media_command(self, msg: ReceiveMessage) -> None:
    """Execute media player commands originating from the Tab5."""
    payload = msg.payload.strip()
    if not payload:
      return

    entity_id = None
    command = None
    parsed_payload: Dict[str, Any] = {}

    parsed = _try_parse_json(payload)
    if isinstance(parsed, dict):
      parsed_payload = parsed
      entity_id = parsed.get("entity_id") or parsed.get("entity")
      if entity_id is not None:
        entity_id = str(entity_id).strip()
      command = _normalise_media_command(
        parsed.get("command") or parsed.get("state") or parsed.get("service")
      )
    elif isinstance(parsed, str):
      payload = parsed.strip()

    if command is None:
      parsed_entity, parsed_command = _parse_simple_command(payload)
      if entity_id is None:
        entity_id = parsed_entity
      if command is None:
        command = _normalise_media_command(parsed_command)

    if command is None and parsed_payload:
      if parsed_payload.get("volume_level") is not None or parsed_payload.get("volume") is not None:
        command = "volume_set"
      elif parsed_payload.get("is_volume_muted") is not None or parsed_payload.get("muted") is not None:
        command = "volume_mute"
      elif parsed_payload.get("source"):
        command = "select_source"
      elif parsed_payload.get("seek_position") is not None or parsed_payload.get("position") is not None:
        command = "media_seek"
      elif parsed_payload.get("media_content_id") and parsed_payload.get("media_content_type"):
        command = "play_media"

    entity_id = self._resolve_target_entity(entity_id, self.media_players)
    if not entity_id:
      _LOGGER.warning("Unhandled media command from Tab5 (unknown entity): %s", msg.payload)
      return

    command = _normalise_media_command(command)
    if not command:
      _LOGGER.warning("Unhandled media command from Tab5: %s", msg.payload)
      return

    service_payload: Dict[str, Any] = {"entity_id": entity_id}

    if command == "browse_media":
      await self._async_media_browse(entity_id, parsed_payload)
      return
    if command == "browse_thumbnail":
      await self._async_media_thumbnail(entity_id, parsed_payload)
      return

    if command in MEDIA_CONTROL_COMMANDS:
      # The popup's controls, checked against the player's features and lists.
      state = self.hass.states.get(entity_id)
      attrs = (state.attributes or {}) if state is not None else {}
      allowed = [candidate["entity_id"] for candidate in self._media_group_candidates(entity_id, state)]
      service, data, error = build_media_control_call(command, parsed_payload, attrs, allowed)
      if service is None:
        _LOGGER.warning("Media command %s for %s refused: %s", command, entity_id, error)
        return
      service_payload.update(data)
      await self.hass.services.async_call("media_player", service, service_payload, blocking=False)
      return

    if command == "volume_set":
      raw_volume = parsed_payload.get("volume_level", parsed_payload.get("volume"))
      volume = _coerce_float(raw_volume)
      if volume is None:
        _LOGGER.warning("Unhandled media volume command from Tab5 (missing volume): %s", msg.payload)
        return
      if volume > 1.0:
        volume = volume / 100.0
      service_payload["volume_level"] = min(1.0, max(0.0, volume))
    elif command == "volume_mute":
      muted = _coerce_bool(parsed_payload.get("is_volume_muted", parsed_payload.get("muted")))
      if muted is None:
        muted = True
      service_payload["is_volume_muted"] = muted
    elif command == "media_seek":
      position = _coerce_float(parsed_payload.get("seek_position", parsed_payload.get("position")))
      if position is None:
        _LOGGER.warning("Unhandled media seek command from Tab5 (missing position): %s", msg.payload)
        return
      service_payload["seek_position"] = position
    elif command == "play_media":
      # The id exactly as the library listed it (a trimmed one may not play).
      content_id = str(parsed_payload.get("media_content_id") or "")
      content_type = str(parsed_payload.get("media_content_type") or "")
      if not content_id.strip() or not content_type.strip():
        _LOGGER.warning("Unhandled play_media command from Tab5 (missing content): %s", msg.payload)
        return
      service_payload["media_content_id"] = content_id
      service_payload["media_content_type"] = content_type

    await self.hass.services.async_call(
      "media_player",
      command,
      service_payload,
      blocking=False,
    )

  async def _async_media_browse(self, entity_id: str, request: Dict[str, Any]) -> None:
    """One level of the player's media browser for the panel (browse_media):
    the children page by page on stat/media/catalog (one fixed topic: the
    direct link takes no wildcard subscription), an error on stat/media."""
    try:
      request_id = int(request.get("request_id") or 0)
    except (TypeError, ValueError):
      request_id = 0
    header: Dict[str, Any] = {
      "version": 1,
      "session": str(request.get("session") or "")[:64],
      "request_id": request_id,
      "entity_id": entity_id,
    }
    # Exactly as the panel got them from the catalog (an empty id included).
    raw_id = request.get("media_content_id")
    raw_type = request.get("media_content_type")
    content_id = "" if raw_id is None else str(raw_id)
    content_type = "" if raw_type is None else str(raw_type)
    normalized = None
    error = ""
    component = self.hass.data.get("media_player")
    entity = component.get_entity(entity_id) if component is not None else None
    browse = getattr(entity, "async_browse_media", None)
    if entity is None or not callable(browse):
      error = "not_supported"
    else:
      try:
        browse_type, browse_id = media_browse_arguments(content_id, content_type)
        result = await browse(media_content_type=browse_type, media_content_id=browse_id)
        normalized = normalize_browse_result(result)
        if normalized is None:
          error = "invalid_result"
      except Exception as err:
        _LOGGER.info("Media library of %s failed: %s", entity_id, type(err).__name__)
        error = "failed"
    if error:
      await mqtt.async_publish(self.hass, f"{self.base_topic}/stat/media",
                               json.dumps({**header, "status": "error", "error": error}), qos=0, retain=False)
      return
    title, items, truncated = normalized
    self._remember_media_thumbnails(items)
    header["title"] = title
    header["parent"] = {"media_content_id": content_id, "media_content_type": content_type}
    if truncated:
      header["truncated"] = True
    for index, text in enumerate(catalog_pages(header, items)):
      await mqtt.async_publish(self.hass, f"{self.base_topic}/stat/media/catalog", text, qos=0, retain=False)

  def _remember_media_thumbnails(self, items: List[Dict[str, Any]]) -> None:
    for item in items:
      url = item.get("thumbnail")
      if isinstance(url, str) and url:
        self._media_thumb_allowed.pop(url, None)
        self._media_thumb_allowed[url] = None
    while len(self._media_thumb_allowed) > MEDIA_THUMB_ALLOWED_MAX:
      self._media_thumb_allowed.pop(next(iter(self._media_thumb_allowed)))

  def _media_thumbnail_url(self, url: str) -> Optional[str]:
    """Absolute URL of a catalog thumbnail; Home Assistant paths signed."""
    if url.startswith(("http://", "https://")):
      return url
    if not url.startswith("/") or url.startswith("//") or get_url is None:
      return None
    path = url
    # Proxy URLs carry their own token; everything else on Home Assistant
    # needs authentication, the brand images too.
    if "token=" not in path and "authSig=" not in path:
      brand_token = None
      if path.startswith("/api/brands/"):
        tokens = self.hass.data.get("brands")
        try:
          brand_token = tokens[-1] if tokens else None
        except Exception:  # pragma: no cover - unexpected container
          brand_token = None
      if brand_token:
        path += ("&" if "?" in path else "?") + "token=" + str(brand_token)
      else:
        try:
          from homeassistant.components.http.auth import async_sign_path
          path = async_sign_path(self.hass, path, timedelta(minutes=5), use_content_user=True)
        except Exception:  # pragma: no cover - depends on the HA version
          return None
    try:
      base = get_url(self.hass, prefer_external=False, allow_internal=True, allow_external=True)
    except Exception:  # pragma: no cover - NoURLAvailableError
      return None
    return base.rstrip("/") + path if isinstance(base, str) and base else None

  async def _async_media_thumbnail(self, entity_id: str, request: Dict[str, Any]) -> None:
    """One library thumbnail as a small JPEG on stat/media/thumb."""
    try:
      thumb_id = int(request.get("thumb_id") or 0)
    except (TypeError, ValueError):
      thumb_id = 0
    url = str(request.get("url") or "").strip()
    size = _media_thumb_size(request.get("size"))
    background = _media_thumb_background(request.get("bg"))
    answer: Dict[str, Any] = {"version": 1, "session": str(request.get("session") or "")[:64],
                              "entity_id": entity_id, "thumb_id": thumb_id}
    encoded = None
    error = ""
    if not url or url not in self._media_thumb_allowed:
      error = "not_allowed"
    else:
      key = f"{size}:{background[0]:02x}{background[1]:02x}{background[2]:02x}:{url}"
      encoded = self._media_thumb_cache.get(key)
      if encoded is None:
        data = None
        resolved = self._media_thumbnail_url(url)
        if resolved:
          # Never log the resolved URL: it carries a token or signature.
          try:
            async with async_get_clientsession(self.hass).get(resolved, timeout=5) as response:
              if response.status == 200:
                data = await response.content.read(MEDIA_COVER_FETCH_MAX_BYTES + 1)
          except Exception:
            data = None
        if not data or len(data) > MEDIA_COVER_FETCH_MAX_BYTES:
          error = "fetch_failed"
        else:
          jpeg = await self.hass.async_add_executor_job(_resize_media_thumbnail, data, size, background)
          if not jpeg:
            error = "convert_failed"
          else:
            encoded = base64.b64encode(jpeg).decode("ascii")
            self._media_thumb_cache[key] = encoded
            while len(self._media_thumb_cache) > MEDIA_THUMB_CACHE_MAX:
              self._media_thumb_cache.pop(next(iter(self._media_thumb_cache)))
    if error:
      answer.update({"status": "error", "error": error})
    else:
      answer.update({"status": "ok", "mime": "image/jpeg", "size": size, "data": encoded})
    await mqtt.async_publish(self.hass, f"{self.base_topic}/stat/media/thumb",
                             json.dumps(answer, separators=(",", ":")), qos=0, retain=False)

  def _served_media_players(self) -> List[str]:
    """The media players served to any panel on this entry's state prefix.

    The group candidates travel in the player's state on the shared prefix
    (ha/statestream/...), which every entry serving that player publishes.
    A list of this entry's own players made the candidates depend on the
    entry that wrote last: the V2 showed a speaker only the S3 is served
    and its join was refused as not_a_candidate (2026-10-19)."""
    players: List[str] = list(self.media_players)
    for bridge in self.hass.data.get(DOMAIN, {}).get("entries", {}).values():
      if bridge is self or getattr(bridge, "ha_prefix", None) != self.ha_prefix:
        continue
      players.extend(getattr(bridge, "media_players", []))
    return _unique_entities(players)

  def _media_group_candidates(self, entity_id: str, state: Optional[State]) -> List[Dict[str, str]]:
    """Players a panel may group with entity_id: media players served on this
    state prefix (_served_media_players) of the same integration that support
    GROUPING (never other entities, so no name or state of an unserved player
    reaches a panel). The same list for every entry, so the candidates a panel
    shows are the ones its join is checked against."""
    attrs = (state.attributes or {}) if state is not None else {}
    try:
      features = int(attrs.get("supported_features") or 0)
    except (TypeError, ValueError):
      features = 0
    if not features & MEDIA_FEATURE_GROUPING:
      return []
    registry = er.async_get(self.hass)
    entry = registry.async_get(entity_id)
    platform = getattr(entry, "platform", None)
    if not platform:
      return []
    found: List[Dict[str, str]] = []
    for other_id in self._served_media_players():
      if other_id == entity_id:
        continue
      other_entry = registry.async_get(other_id)
      other = self.hass.states.get(other_id)
      if other is None or getattr(other_entry, "platform", None) != platform:
        continue
      try:
        other_features = int((other.attributes or {}).get("supported_features") or 0)
      except (TypeError, ValueError):
        other_features = 0
      if not other_features & MEDIA_FEATURE_GROUPING:
        continue
      found.append({"entity_id": other_id, "name": str(other.name or other_id), "state": str(other.state)})
    found.sort(key=lambda candidate: candidate["name"].lower())
    return found

  def _add_media_group(self, entity_id: str, state: State, payload: Dict[str, Any]) -> None:
    candidates = self._media_group_candidates(entity_id, state)
    if candidates:
      payload.update(media_control_fields(state.attributes or {}, candidates))

  def _resolve_target_entity(self, entity_id: Optional[str], candidates: List[str]) -> Optional[str]:
    """Accept only a configured entity; legacy commands may omit a single target."""
    if entity_id:
      entity_id = entity_id.strip()
    return resolve_control_entity(entity_id, candidates)

  @callback
  def _handle_state_event(self, event) -> None:
    entity_id = event.data.get("entity_id")
    new_state = event.data.get("new_state")
    if not entity_id:
      return
    vacuum = getattr(self, "_vacuum_of_companion", {}).get(entity_id)
    if vacuum is not None:
      self.hass.async_create_task(self._async_publish_detail_state(vacuum, self.hass.states.get(vacuum)))
      if entity_id not in self.tracked_entities:
        return
    if entity_id.startswith("weather.") and entity_id in self.weathers:
      self._sync_weather_subscriptions()
    if entity_id in getattr(self, "calendars", []):
      # The state turns on and off when an event starts or ends; edits of
      # future events show up through the periodic refresh.
      self._schedule_calendar_refresh([entity_id])
    if new_state is None:
      if entity_id in getattr(self, "numbers", []) + getattr(self, "selects", []) + getattr(self, "datetimes", []):
        self.hass.async_create_task(self._async_publish_editable_state(entity_id, None))
      if entity_id in self.binary_sensors:
        self.hass.async_create_task(
          self._async_publish_binary_sensor_absent_state(entity_id)
        )
      elif entity_id in self.switches:
        self.hass.async_create_task(self._async_publish_switch_absent_state(entity_id))
      if entity_id in self._detail_entities():
        self.hass.async_create_task(self._async_publish_detail_state(entity_id, None))
      return

    self.hass.async_create_task(self._async_publish_entity_state(entity_id, new_state))

    # Live icon updates without full grid reload.
    if entity_id in self.tracked_entities:
      if _is_weather_entity(entity_id):
        icon = _weather_icon_from_state(new_state, self.hass) or ""
      elif entity_id.startswith("media_player."):
        icon = _extract_media_player_mdi_icon(new_state, self.hass) or ""
      else:
        icon = _extract_mdi_icon(new_state, self.hass) or ""
      if self._icon_cache.get(entity_id, "") != icon:
        self._icon_cache[entity_id] = icon
        self._schedule_icon_refresh()
      # Names and units travel in the configuration. A panel told "push"
      # stops asking for it every minute, so a rename, a new unit or an entity
      # missing from the last configuration republishes it here; the
      # signature check in async_publish_config_to_device() skips the rest.
      meta = _config_meta_key(new_state)
      if self._config_meta_cache.get(entity_id) != meta:
        self._config_meta_cache[entity_id] = meta
        self._schedule_config_refresh(CONFIG_META_PUSH_DELAYS)

  def _schedule_config_refresh(self, delays: Optional[Tuple[float, ...]] = None) -> None:
    if not self.config_topic:
      return
    if self._config_refresh_pending > 0:
      return
    if delays is None:
      delays = (6.0, 30.0, 120.0)

    self._config_refresh_pending = len(delays)
    if self._config_refresh_pending == 0:
      return

    def _refresh(_now) -> None:
      asyncio.run_coroutine_threadsafe(
        self.async_publish_config_to_device(),
        self.hass.loop,
      )
      self._config_refresh_pending -= 1
      if self._config_refresh_pending <= 0:
        self._config_refresh_handles = []
        self._config_refresh_pending = 0

    for delay in delays:
      self._config_refresh_handles.append(async_call_later(self.hass, delay, _refresh))

  def _schedule_icon_refresh(self, delay: float = 2.0) -> None:
    if not self.icons_topic:
      return
    if self._icon_refresh_handle:
      return

    def _refresh(_now) -> None:
      self._icon_refresh_handle = None
      asyncio.run_coroutine_threadsafe(
        self._async_publish_icon_update(),
        self.hass.loop,
      )

    self._icon_refresh_handle = async_call_later(self.hass, delay, _refresh)

  async def _async_publish_icon_update(self) -> None:
    """Publish only the icon map; lightweight, no full config push."""
    if not self.icons_topic:
      return
    # Icon translations of new entities' integrations first (entity_icons).
    await entity_icons.async_load_entity_icons(self.hass, self.tracked_entities)
    # Entities and registry overrides may become available after startup without
    # a state event. Never follow a fresh config with an older empty icon map.
    self._prime_icon_cache()
    payload = json.dumps(self._icon_cache)
    await mqtt.async_publish(self.hass, self.icons_topic, payload, qos=0, retain=False)

  async def _get_weather_forecast(
    self,
    entity_id: str,
    forecast_type: str,
  ) -> Optional[List[Dict[str, Any]]]:
    state = self.hass.states.get(entity_id)
    features = (state.attributes or {}).get("supported_features") if state else None
    required_feature = FORECAST_FEATURES.get(forecast_type)
    if isinstance(features, int) and required_feature and not features & required_feature:
      return None

    now = dt_util.utcnow()
    cache_key = (entity_id, forecast_type)
    cached = self._forecast_cache.get(cache_key)
    if cached and (now - cached[0]) < FORECAST_CACHE_TTL:
      return cached[1]

    forecast = await self._fetch_weather_forecast(entity_id, forecast_type)
    updated = self._forecast_cache.get(cache_key)
    if updated is not cached:
      # A subscription update received during the service call is newer.
      return updated[1] if updated else None
    if forecast:
      self._forecast_cache[cache_key] = (now, forecast)
    return forecast

  async def _fetch_weather_forecast(
    self,
    entity_id: str,
    forecast_type: str,
  ) -> Optional[List[Dict[str, Any]]]:
    forecast: Optional[List[Dict[str, Any]]] = None

    if async_get_forecasts:
      try:
        result = await async_get_forecasts(self.hass, entity_id, forecast_type)
      except TypeError:
        try:
          result = await async_get_forecasts(self.hass, entity_id)
        except Exception as err:  # pragma: no cover - optional helper
          _LOGGER.debug("Tab5 LVGL: async_get_forecasts failed for %s (%s)", entity_id, err)
          result = None
      except Exception as err:  # pragma: no cover - optional helper
        _LOGGER.debug("Tab5 LVGL: async_get_forecasts failed for %s (%s)", entity_id, err)
        result = None

      if result is not None:
        forecast = _extract_forecast_from_result(result, entity_id)

    if forecast is None:
      try:
        response = await self.hass.services.async_call(
          "weather",
          "get_forecasts",
          {"entity_id": entity_id, "type": forecast_type},
          blocking=True,
          return_response=True,
        )
      except TypeError:
        try:
          await self.hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": forecast_type},
            blocking=True,
          )
        except Exception as err:
          _LOGGER.debug("Tab5 LVGL: weather.get_forecasts failed for %s (%s)", entity_id, err)
        response = None
      except Exception as err:
        _LOGGER.debug("Tab5 LVGL: weather.get_forecasts failed for %s (%s)", entity_id, err)
        response = None

      if response is not None:
        forecast = _extract_forecast_from_result(response, entity_id)

    forecast = _sanitize_forecast_list(forecast)
    if not forecast:
      return None
    _apply_forecast_icons(forecast)
    if forecast_type == FORECAST_DAILY_TYPE and len(forecast) > FORECAST_DAILY_LIMIT:
      forecast = forecast[:FORECAST_DAILY_LIMIT]
    return forecast

  def _prime_icon_cache(self) -> None:
    if not self.tracked_entities:
      return
    for entity_id in self.tracked_entities:
      state = self.hass.states.get(entity_id)
      if not state:
        self._icon_cache[entity_id] = ""
        continue
      if _is_weather_entity(entity_id):
        icon = _weather_icon_from_state(state, self.hass) or ""
      elif entity_id.startswith("media_player."):
        icon = _extract_media_player_mdi_icon(state, self.hass) or ""
      else:
        icon = _extract_mdi_icon(state, self.hass) or ""
      self._icon_cache[entity_id] = icon

  def _build_state_payload(self, entity_id: str, state: State) -> str:
    if entity_id.startswith("binary_sensor."):
      return json.dumps(
        build_binary_sensor_state_payload(
          state.state,
          state.attributes or {},
          state.last_changed,
          icon=_extract_mdi_icon(state, self.hass),
        )
      )
    if entity_id.startswith("light."):
      payload: Dict[str, Any] = {"state": state.state}
      attrs = state.attributes or {}
      supported_modes = attrs.get("supported_color_modes")
      if supported_modes:
        payload["supported_color_modes"] = list(supported_modes)
      color_mode = attrs.get("color_mode")
      if color_mode:
        payload["color_mode"] = color_mode
      brightness_pct = attrs.get("brightness_pct")
      if brightness_pct is None:
        brightness = attrs.get("brightness")
        if isinstance(brightness, (int, float)):
          brightness_pct = round(brightness / 255 * 100)
      if brightness_pct is not None:
        payload["brightness_pct"] = brightness_pct

      # Preserve Home Assistant's native CCT state and range. A CCT-only
      # light can also expose converted rgb_color/hs_color attributes; those
      # values describe its current appearance, not additional capabilities.
      color_temp_kelvin = attrs.get("color_temp_kelvin")
      if not isinstance(color_temp_kelvin, (int, float)):
        color_temp_mired = attrs.get("color_temp")
        if isinstance(color_temp_mired, (int, float)) and color_temp_mired > 0:
          color_temp_kelvin = 1_000_000 / color_temp_mired
      if isinstance(color_temp_kelvin, (int, float)) and color_temp_kelvin > 0:
        payload["color_temp_kelvin"] = round(color_temp_kelvin)

      min_color_temp_kelvin = attrs.get("min_color_temp_kelvin")
      if not isinstance(min_color_temp_kelvin, (int, float)):
        max_mireds = attrs.get("max_mireds")
        if isinstance(max_mireds, (int, float)) and max_mireds > 0:
          min_color_temp_kelvin = 1_000_000 / max_mireds
      if isinstance(min_color_temp_kelvin, (int, float)) and min_color_temp_kelvin > 0:
        payload["min_color_temp_kelvin"] = round(min_color_temp_kelvin)

      max_color_temp_kelvin = attrs.get("max_color_temp_kelvin")
      if not isinstance(max_color_temp_kelvin, (int, float)):
        min_mireds = attrs.get("min_mireds")
        if isinstance(min_mireds, (int, float)) and min_mireds > 0:
          max_color_temp_kelvin = 1_000_000 / min_mireds
      if isinstance(max_color_temp_kelvin, (int, float)) and max_color_temp_kelvin > 0:
        payload["max_color_temp_kelvin"] = round(max_color_temp_kelvin)

      rgb = attrs.get("rgb_color")
      if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        r, g, b = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        payload["rgb_color"] = [r, g, b]
        payload["color"] = f"#{r:02X}{g:02X}{b:02X}"
      hs = attrs.get("hs_color")
      if isinstance(hs, (list, tuple)) and len(hs) >= 2:
        payload["hs_color"] = [float(hs[0]), float(hs[1])]
      return json.dumps(payload)
    if entity_id.startswith("cover."):
      return json.dumps(build_cover_state_payload(state.state, state.attributes or {}))
    if entity_id.startswith("climate."):
      attrs = state.attributes or {}
      unit = getattr(self.hass.config.units, "temperature_unit", None)
      return json.dumps(
        build_climate_state_payload(state.state, attrs, unit),
        default=str,
      )
    if entity_id.startswith("media_player."):
      payload = _extract_media_player_payload(state, self.hass)
      self._add_media_group(entity_id, state, payload)
      return json.dumps(payload, default=str)
    if entity_id.startswith("sensor."):
      return sensor_live_state_payload(state)
    # Preserve the established wire format for existing switch entities.
    if entity_domain(entity_id) == "switch" and state.state in ("on", "off", "unavailable"):
      return state.state
    if entity_domain(entity_id) in SWITCH_DOMAINS:
      return json.dumps(build_switch_state_payload(entity_id, state.state, state.attributes or {}))
    return state.state.replace(",", ".")

  @callback
  def _weather_started(self, _hass) -> None:
    self._sync_weather_subscriptions()

  @callback
  def _sync_weather_subscriptions(self) -> None:
    """Use the same forecast subscriptions as Home Assistant's weather UI."""
    if not self._runtime_setup_complete or not self.hass.is_running:
      return
    component = self.hass.data.get(WEATHER_DATA_COMPONENT)
    desired = {}
    for entity_id in self.weathers:
      entity = component.get_entity(entity_id) if component else None
      if entity is None or self.hass.states.get(entity_id) is None:
        continue
      features = entity.supported_features or 0
      for forecast_type, feature in FORECAST_FEATURES.items():
        if features & feature:
          desired[(entity_id, forecast_type)] = entity

    for key, (entity, unsubscribe, _token) in tuple(self._weather_subscriptions.items()):
      if desired.get(key) is not entity:
        self._weather_subscriptions.pop(key)
        unsubscribe()
        self._forecast_cache.pop(key, None)
    for key, entity in desired.items():
      if key not in self._weather_subscriptions:
        self._subscribe_weather_forecast(key, entity)
    for entity_id in tuple(self._weather_last_payload):
      if entity_id not in self.weathers:
        self._weather_last_payload.pop(entity_id, None)
        self._weather_revision.pop(entity_id, None)

  @callback
  def _subscribe_weather_forecast(self, key, entity) -> None:
    entity_id, forecast_type = key
    token = object()

    @callback
    def _forecast_updated(forecast) -> None:
      subscription = self._weather_subscriptions.get(key)
      if not self._runtime_setup_complete or subscription is None or subscription[2] is not token:
        return
      cleaned = _sanitize_forecast_list(forecast) or []
      _apply_forecast_icons(cleaned)
      self._forecast_cache[key] = (dt_util.utcnow(), cleaned)
      self._weather_revision[entity_id] = self._weather_revision.get(entity_id, 0) + 1
      self._queue_weather_update(entity_id)

    unsubscribe = entity.async_subscribe_forecast(forecast_type, _forecast_updated)
    self._weather_subscriptions[key] = (entity, unsubscribe, token)
    self._forecast_cache[key] = (dt_util.utcnow(), [])
    # Subscribe before requesting the initial snapshot so later updates cannot be lost.
    self._weather_initial_updates.setdefault(entity_id, set()).add(forecast_type)
    self._queue_weather_update(entity_id)

  @callback
  def _queue_weather_update(self, entity_id: str) -> None:
    if not self._runtime_setup_complete or entity_id not in self.weathers:
      return
    self._weather_pending.add(entity_id)
    if self._weather_update_task is None:
      # Coalesce same-loop day/night/hourly callbacks without a timed delay.
      self._weather_update_task = self.hass.async_create_task(
        self._async_process_weather_updates(), eager_start=False
      )

  async def _async_process_weather_updates(self) -> None:
    try:
      while self._runtime_setup_complete and self._weather_pending:
        entity_id = self._weather_pending.pop()
        initial_types = self._weather_initial_updates.pop(entity_id, set())
        try:
          for forecast_type in initial_types:
            subscription = self._weather_subscriptions.get((entity_id, forecast_type))
            if subscription is not None:
              entity = subscription[0]
              try:
                await entity.async_update_listeners({forecast_type})
              except Exception:
                _LOGGER.debug("Tab5 initial forecast unavailable for %s (%s)",
                              entity_id, forecast_type, exc_info=True)
          if entity_id not in self.weathers or not self._owns_state_publish(entity_id):
            continue
          state = self.hass.states.get(entity_id)
          if state is not None and self._runtime_setup_complete:
            await self._async_publish_weather_state(entity_id, state, only_if_changed=True)
        except Exception:
          _LOGGER.debug("Tab5 weather update failed for %s", entity_id, exc_info=True)
    finally:
      self._weather_update_task = None

  async def _async_stop_weather_updates(self, event=None) -> None:
    """Remove forecast/start/stop listeners and cancel an in-flight publication."""
    self._runtime_setup_complete = False
    if event is not None:
      # Called by the one-time stop listener itself: Home Assistant removed it
      # before the call, and removing it again logs an error (issue #15).
      self._unsub_weather_stop = None
    for name in ("_unsub_weather_stop", "_unsub_weather_started"):
      unsubscribe = getattr(self, name)
      if unsubscribe is not None:
        unsubscribe()
        setattr(self, name, None)
    subscriptions = list(self._weather_subscriptions.values())
    self._weather_subscriptions.clear()
    for _entity, unsubscribe, _token in subscriptions:
      unsubscribe()
    task = self._weather_update_task
    if task is not None:
      task.cancel()
      try:
        await task
      except asyncio.CancelledError:
        pass
    self._weather_update_task = None
    self._weather_pending.clear()
    self._weather_initial_updates.clear()
    self._weather_last_payload.clear()
    self._weather_revision.clear()
    self._forecast_cache.clear()

  async def _async_publish_weather_state(
    self, entity_id: str, state: State, retain: bool = True, *, only_if_changed: bool = False
  ) -> None:
    revision = self._weather_revision.get(entity_id, 0)
    payload = await self._build_weather_payload(entity_id, state)
    if not self._runtime_setup_complete or revision != self._weather_revision.get(entity_id, 0):
      return
    if only_if_changed and self._weather_last_payload.get(entity_id) == payload:
      return
    topic = self._ha_topic_for_entity(entity_id, "weather")
    await mqtt.async_publish(self.hass, topic, payload, qos=0, retain=retain)
    if entity_id in self.weathers:
      self._weather_last_payload[entity_id] = payload

  async def _build_weather_payload(self, entity_id: str, state: State) -> str:
    payload = _extract_weather_payload(state, self.hass)
    daily_forecast = payload.get("forecast")
    if not isinstance(daily_forecast, list) or not daily_forecast:
      daily_forecast = await self._get_weather_forecast(entity_id, FORECAST_DAILY_TYPE)

    twice_daily_forecast = None
    if not daily_forecast:
      twice_daily_forecast = await self._get_weather_forecast(entity_id, FORECAST_TWICE_DAILY_TYPE)
      if twice_daily_forecast:
        daily_forecast = _build_daily_forecast_from_periods(twice_daily_forecast, twice_daily=True)

    hourly_forecast = await self._get_weather_forecast(entity_id, FORECAST_HOURLY_TYPE)

    prepared_daily: List[Dict[str, Any]] = []
    if isinstance(daily_forecast, list) and daily_forecast:
      prepared_daily = [dict(entry) for entry in daily_forecast if isinstance(entry, dict)]
      _apply_forecast_icons(prepared_daily)
      for entry in prepared_daily:
        local_day = _forecast_entry_local_date(entry)
        if local_day is not None:
          entry["date_local"] = local_day.isoformat()
      if hourly_forecast and not twice_daily_forecast:
        prepared_daily = _merge_hourly_precip_into_daily(prepared_daily, hourly_forecast)

    if hourly_forecast:
      built_daily = _build_daily_forecast_from_periods(hourly_forecast)
      if prepared_daily:
        by_day: Dict[str, Dict[str, Any]] = {}
        for entry in built_daily:
          local_day = entry.get("date_local")
          if isinstance(local_day, str) and local_day:
            by_day[local_day] = entry
        for entry in prepared_daily:
          local_day = entry.get("date_local")
          if isinstance(local_day, str) and local_day:
            by_day[local_day] = entry
        prepared_daily = [by_day[key] for key in sorted(by_day.keys())]
      else:
        prepared_daily = built_daily

    if prepared_daily:
      payload["forecast"] = _compact_daily_forecast(prepared_daily)

    if hourly_forecast:
      prepared_hourly = _compact_hourly_forecast(hourly_forecast)
      if prepared_hourly:
        payload["forecast_hourly"] = prepared_hourly

    # The panel shows the moon variants of the icons between sunset and sunrise.
    sun = _weather_sun(self.hass, payload)
    if sun:
      payload["sun"] = sun

    return json.dumps(payload)

  def _ha_topic_for_entity(self, entity_id: str, suffix: str) -> str:
    path = entity_id.replace(".", "/")
    return f"{self.ha_prefix}/{path}/{suffix}"

  def _build_sensor_meta(self) -> List[Dict[str, Any]]:
    meta: List[Dict[str, Any]] = []
    for entity_id in self.sensors:
      entry: Dict[str, Any] = {"entity_id": entity_id}
      state: Optional[State] = self.hass.states.get(entity_id)
      if state:
        unit = state.attributes.get("unit_of_measurement")
        name = state.name
        value = state.state
        if entity_id.startswith("media_player."):
          icon = _extract_media_player_mdi_icon(state, self.hass)
        else:
          icon = _extract_mdi_icon(state, self.hass)
        if isinstance(unit, str) and unit.strip():
          entry["unit"] = unit.strip()
        if isinstance(name, str) and name.strip():
          entry["name"] = name.strip()
        if isinstance(value, str) and value.strip():
          entry["value"] = value.strip()
        if isinstance(icon, str) and icon.strip():
          entry["icon"] = icon.strip()
        entry["state_kind"] = sensor_state_kind(state)
      meta.append(entry)
    return meta

  def _build_weather_meta(self) -> List[Dict[str, Any]]:
    meta: List[Dict[str, Any]] = []
    for entity_id in self.weathers:
      entry: Dict[str, Any] = {"entity_id": entity_id}
      state: Optional[State] = self.hass.states.get(entity_id)
      if state:
        name = state.name
        if isinstance(name, str) and name.strip():
          entry["name"] = name.strip()
        icon = _weather_icon_from_state(state, self.hass)
        if isinstance(icon, str) and icon.strip():
          entry["icon"] = icon.strip()
      meta.append(entry)
    return meta

  def _build_entity_meta(self, entities: List[str]) -> List[Dict[str, str]]:
    meta: List[Dict[str, str]] = []
    for entity_id in entities:
      entry: Dict[str, str] = {"entity_id": entity_id}
      state: Optional[State] = self.hass.states.get(entity_id)
      if state:
        name = state.name
        value = state.state
        icon = _extract_mdi_icon(state, self.hass)
        if isinstance(name, str) and name.strip():
          entry["name"] = name.strip()
        if isinstance(value, str) and value.strip():
          entry["state"] = value.strip()
        if isinstance(icon, str) and icon.strip():
          entry["icon"] = icon.strip()
      meta.append(entry)
    return meta

  def _build_binary_sensor_meta(self) -> List[Dict[str, Any]]:
    meta: List[Dict[str, Any]] = []
    for entity_id in self.binary_sensors:
      entry: Dict[str, Any] = {"entity_id": entity_id}
      state: Optional[State] = self.hass.states.get(entity_id)
      if state:
        entry = build_binary_sensor_meta_entry(
          entity_id,
          state.state,
          state.attributes or {},
          state.last_changed,
          name=state.name,
          icon=_extract_mdi_icon(state, self.hass),
        )
      meta.append(entry)
    return meta

  def _build_scene_meta(self) -> List[Dict[str, str]]:
    entities = list({entity for entity in self.scene_map.values() if entity})
    return self._build_entity_meta(entities)

  async def _build_energy_meta(self, categories: set[str] | None = None) -> List[Dict[str, Any]]:
    """Build energy source list from HA Energy Dashboard config."""
    currency = self.hass.config.currency or "EUR"
    if async_get_energy_manager is None:
      return []
    try:
      manager = await async_get_energy_manager(self.hass)
    except Exception:
      return []
    prefs = _energy_prefs_as_before(manager.data)
    if not prefs:
      return []
    sources = prefs.get("energy_sources") or []
    devices = prefs.get("device_consumption") or []
    devices_water = prefs.get("device_consumption_water") or []
    entries: List[Dict[str, Any]] = []
    energy_runtime = self.hass.data.get("energy") or {}
    cost_sensors = energy_runtime.get("cost_sensors") or {}

    def _has_cost_config(
      config: dict[str, Any], cost_key: str, energy_stat: str | None
    ) -> bool:
      return bool(
        config.get(cost_key)
        or (
          isinstance(energy_stat, str)
          and energy_stat.strip()
          and cost_sensors.get(energy_stat.strip())
        )
        or config.get("entity_energy_price")
        or config.get("number_energy_price") is not None
      )

    def _has_export_cost_config(config: dict[str, Any], energy_stat: str | None) -> bool:
      return bool(
        config.get("stat_compensation")
        or (
          isinstance(energy_stat, str)
          and energy_stat.strip()
          and cost_sensors.get(energy_stat.strip())
        )
        or config.get("entity_energy_price_export")
        or config.get("number_energy_price_export") is not None
        or config.get("entity_energy_price")
        or config.get("number_energy_price") is not None
      )

    for source in sources:
      src_type = source.get("type")
      if src_type == "solar":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          state = self.hass.states.get(stat_id)
          entry: Dict[str, Any] = {"id": stat_id, "category": "solar", "sign": 1}
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)

      elif src_type == "grid":
        if "stat_energy_from" in source:
          stat_id = source.get("stat_energy_from")
          if stat_id:
            state = self.hass.states.get(stat_id)
            entry = {"id": stat_id, "category": "grid", "sign": 1}
            entry["_has_cost"] = _has_cost_config(source, "stat_cost", stat_id)
            if state and state.attributes.get("friendly_name"):
              entry["name"] = state.attributes["friendly_name"]
            if state and state.attributes.get("unit_of_measurement"):
              entry["unit"] = state.attributes["unit_of_measurement"]
            entries.append(entry)
          stat_id_to = source.get("stat_energy_to")
          if stat_id_to:
            state = self.hass.states.get(stat_id_to)
            entry = {"id": stat_id_to, "category": "grid", "sign": -1}
            entry["_has_cost"] = _has_export_cost_config(source, stat_id_to)
            if state and state.attributes.get("friendly_name"):
              entry["name"] = state.attributes["friendly_name"]
            if state and state.attributes.get("unit_of_measurement"):
              entry["unit"] = state.attributes["unit_of_measurement"]
            entries.append(entry)
        for flow in source.get("flow_from") or []:
          stat_id = flow.get("stat_energy_from")
          if not stat_id:
            continue
          state = self.hass.states.get(stat_id)
          entry = {"id": stat_id, "category": "grid", "sign": 1}
          entry["_has_cost"] = _has_cost_config(flow, "stat_cost", stat_id)
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)
        for flow in source.get("flow_to") or []:
          stat_id = flow.get("stat_energy_to")
          if not stat_id:
            continue
          state = self.hass.states.get(stat_id)
          entry = {"id": stat_id, "category": "grid", "sign": -1}
          entry["_has_cost"] = _has_cost_config(flow, "stat_compensation", stat_id)
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)

      elif src_type == "battery":
        for key, sign in [("stat_energy_from", 1), ("stat_energy_to", -1)]:
          stat_id = source.get(key)
          if not stat_id:
            continue
          state = self.hass.states.get(stat_id)
          entry = {"id": stat_id, "category": "battery", "sign": sign}
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)

      elif src_type == "gas":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          state = self.hass.states.get(stat_id)
          entry = {"id": stat_id, "category": "gas", "sign": 1}
          entry["_has_cost"] = _has_cost_config(source, "stat_cost", stat_id)
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)

      elif src_type == "water":
        stat_id = source.get("stat_energy_from")
        if stat_id:
          state = self.hass.states.get(stat_id)
          entry = {"id": stat_id, "category": "water", "sign": 1}
          entry["_has_cost"] = _has_cost_config(source, "stat_cost", stat_id)
          if state and state.attributes.get("friendly_name"):
            entry["name"] = state.attributes["friendly_name"]
          if state and state.attributes.get("unit_of_measurement"):
            entry["unit"] = state.attributes["unit_of_measurement"]
          entries.append(entry)

    for dev in devices:
      stat_id = dev.get("stat_consumption")
      if stat_id:
        state = self.hass.states.get(stat_id)
        entry = {"id": stat_id, "category": "device", "sign": 1}
        name = dev.get("name") or (
          state.attributes.get("friendly_name") if state else None
        )
        if name:
          entry["name"] = name
        if state and state.attributes.get("unit_of_measurement"):
          entry["unit"] = state.attributes["unit_of_measurement"]
        entries.append(entry)

    for dev in devices_water:
      stat_id = dev.get("stat_consumption")
      if stat_id:
        state = self.hass.states.get(stat_id)
        entry = {"id": stat_id, "category": "device_water", "sign": 1}
        name = dev.get("name") or (
          state.attributes.get("friendly_name") if state else None
        )
        if name:
          entry["name"] = name
        if state and state.attributes.get("unit_of_measurement"):
          entry["unit"] = state.attributes["unit_of_measurement"]
        entries.append(entry)

    # Add cost meta entries for sources that have stat_cost
    cost_cats = {"grid", "gas", "water"}
    cost_meta: List[Dict[str, Any]] = []
    for e in entries:
      if e["category"] in cost_cats and e.get("_has_cost"):
        cost_meta.append({
          "id": f"{e['id']}_cost",
          "category": e["category"],
          "sign": e["sign"],
          "name": f"{e.get('name', e['id'])} ({currency})",
          "unit": currency,
          "is_cost": True,
        })
    entries.extend(cost_meta)

    # Add total entries for categories with multiple members
    category_names = {
      "solar": "PV gesamt",
      "grid": "Netz gesamt",
      "battery": "Batterie gesamt",
      "gas": "Gas gesamt",
      "water": "Wasser gesamt",
      "device": "Geräte gesamt",
      "device_water": "Wassergeräte gesamt",
    }
    kwh_entries = [e for e in entries if not e.get("is_cost")]
    cost_entries = [e for e in entries if e.get("is_cost")]
    for group, is_cost in [(kwh_entries, False), (cost_entries, True)]:
      cat_groups: Dict[str, list] = {}
      for e in group:
        cat_groups.setdefault(e["category"], []).append(e)
      for cat, members in cat_groups.items():
        if len(members) < 2:
          continue
        base_name = category_names.get(cat, f"{cat} gesamt")
        total_entry: Dict[str, Any] = {
          "id": f"{cat}_total" + ("_cost" if is_cost else ""),
          "category": cat,
          "sign": 1,
          "name": f"{base_name} ({currency})" if is_cost else base_name,
          "is_total": True,
        }
        if is_cost:
          total_entry["unit"] = currency
          total_entry["is_cost"] = True
        elif members[0].get("unit"):
          total_entry["unit"] = members[0]["unit"]
        entries.append(total_entry)

    for e in entries:
      e.pop("_has_cost", None)

    # Add Gesamtverbrauch and Nicht erfasster Verbrauch meta
    electricity_cats = {"solar", "grid", "battery"}
    has_electricity = any(e["category"] in electricity_cats for e in entries
                         if not e.get("is_total") and not e.get("is_cost"))
    if has_electricity:
      entries.append({
        "id": "consumption_total",
        "category": "consumption",
        "sign": 1,
        "name": "Gesamtverbrauch",
        "unit": "kWh",
        "is_total": True,
      })
      has_devices = any(e["category"] == "device" for e in entries
                        if not e.get("is_total") and not e.get("is_cost"))
      if has_devices:
        entries.append({
          "id": "consumption_untracked",
          "category": "consumption",
          "sign": 1,
          "name": "Nicht erfasster Verbrauch",
          "unit": "kWh",
          "is_total": True,
        })

    if categories:
      categories = categories | {"consumption"}
      entries = [e for e in entries if e["category"] in categories]

    return entries


def _access_codes_of(data: Dict[str, Any]) -> Dict[str, List[str]]:
  """CONF_ACCESS_CODES of one config entry: entity_id -> codes.

  Entries a newer or edited configuration made unusable are skipped, so a
  broken entry falls back to the check of Home Assistant and the device.
  """
  result: Dict[str, List[str]] = {}
  raw = data.get(CONF_ACCESS_CODES)
  if not isinstance(raw, dict):
    return result
  for entity_id, text in raw.items():
    if not isinstance(entity_id, str):
      continue
    try:
      codes = parse_access_codes(text)
    except ValueError:
      continue
    if codes:
      result[entity_id] = codes
  return result


def _unique_entities(entities: List[str]) -> List[str]:
  seen = set()
  result: List[str] = []
  for entity_id in entities:
    cleaned = (entity_id or "").strip()
    if not cleaned or cleaned in seen:
      continue
    seen.add(cleaned)
    result.append(cleaned)
  return result


def _is_weather_entity(entity_id: str) -> bool:
  return isinstance(entity_id, str) and entity_id.startswith("weather.")


def _split_weather_entities(entities: List[str]) -> Tuple[List[str], List[str]]:
  weathers: List[str] = []
  sensors: List[str] = []
  for entity_id in entities:
    if _is_weather_entity(entity_id):
      weathers.append(entity_id)
    else:
      sensors.append(entity_id)
  return _unique_entities(weathers), _unique_entities(sensors)


def _weather_number(value: Any) -> Optional[float]:
  if isinstance(value, bool):
    return None
  if isinstance(value, (int, float)):
    return float(value)
  if isinstance(value, str):
    text = value.strip().replace(",", ".")
    if not text:
      return None
    try:
      return float(text)
    except ValueError:
      return None
  return None


def _forecast_entry_local_date(entry: Dict[str, Any]) -> Optional[date]:
  raw = entry.get("datetime") or entry.get("date")
  if isinstance(raw, datetime):
    try:
      return dt_util.as_local(raw).date()
    except Exception:
      return raw.date()
  if isinstance(raw, date):
    return raw
  if not isinstance(raw, str):
    return None

  parsed = dt_util.parse_datetime(raw)
  if parsed is not None:
    try:
      return dt_util.as_local(parsed).date()
    except Exception:
      return parsed.date()

  try:
    return date.fromisoformat(raw[:10])
  except ValueError:
    return None


def _forecast_entry_local_datetime(entry: Dict[str, Any]) -> Optional[datetime]:
  raw = entry.get("datetime")
  if isinstance(raw, datetime):
    try:
      return dt_util.as_local(raw)
    except Exception:
      return raw
  if not isinstance(raw, str):
    return None

  parsed = dt_util.parse_datetime(raw)
  if parsed is None:
    return None
  try:
    return dt_util.as_local(parsed)
  except Exception:
    return parsed


def _merge_hourly_precip_into_daily(
  daily_forecast: List[Dict[str, Any]],
  hourly_forecast: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  hourly_by_day: Dict[date, Dict[str, Any]] = {}

  for entry in hourly_forecast:
    if not isinstance(entry, dict):
      continue
    forecast_day = _forecast_entry_local_date(entry)
    if forecast_day is None:
      continue

    bucket = hourly_by_day.setdefault(
      forecast_day,
      {
        "precipitation_total": 0.0,
        "has_precipitation": False,
        "precipitation_probability_max": 0.0,
        "has_probability": False,
      },
    )

    precipitation = _weather_number(entry.get("precipitation"))
    if precipitation is not None:
      bucket["precipitation_total"] += precipitation
      bucket["has_precipitation"] = True

    precipitation_probability = _weather_number(entry.get("precipitation_probability"))
    if precipitation_probability is not None:
      bucket["precipitation_probability_max"] = max(
        bucket["precipitation_probability_max"],
        precipitation_probability,
      )
      bucket["has_probability"] = True

  merged: List[Dict[str, Any]] = []
  for entry in daily_forecast:
    if not isinstance(entry, dict):
      continue
    out = dict(entry)
    forecast_day = _forecast_entry_local_date(out)
    bucket = hourly_by_day.get(forecast_day) if forecast_day is not None else None
    if bucket:
      if bucket["has_precipitation"]:
        out["precipitation"] = round(bucket["precipitation_total"], 1)
      if bucket["has_probability"]:
        out["precipitation_probability"] = int(round(bucket["precipitation_probability_max"]))
    merged.append(out)

  return merged


def _build_daily_forecast_from_periods(
  forecast: List[Dict[str, Any]], *, twice_daily: bool = False,
) -> List[Dict[str, Any]]:
  """Aggregate local dates, using period lows and daytime icons for twice-daily data."""
  buckets: Dict[date, Dict[str, Any]] = {}

  for entry in forecast:
    if not isinstance(entry, dict):
      continue
    forecast_day = _forecast_entry_local_date(entry)
    if forecast_day is None:
      continue

    bucket = buckets.setdefault(
      forecast_day,
      {
        "high": None,
        "low": None,
        "precipitation_total": 0.0,
        "has_precipitation": False,
        "precipitation_probability_max": 0.0,
        "has_probability": False,
        "midday_distance": 99,
        "condition": None,
        "icon": None,
        "datetime": None,
      },
    )

    temperature = _weather_number(entry.get("temperature"))
    if temperature is not None:
      bucket["high"] = temperature if bucket["high"] is None else max(bucket["high"], temperature)
    low = _weather_number(entry.get("templow")) if twice_daily else None
    if low is None:
      low = temperature
    if low is not None:
      bucket["low"] = low if bucket["low"] is None else min(bucket["low"], low)

    precipitation = _weather_number(entry.get("precipitation"))
    if precipitation is not None:
      bucket["precipitation_total"] += precipitation
      bucket["has_precipitation"] = True

    precipitation_probability = _weather_number(entry.get("precipitation_probability"))
    if precipitation_probability is not None:
      bucket["precipitation_probability_max"] = max(
        bucket["precipitation_probability_max"],
        precipitation_probability,
      )
      bucket["has_probability"] = True

    local_dt = _forecast_entry_local_datetime(entry)
    hour = local_dt.hour if local_dt is not None else None
    distance = abs(hour - 12) if hour is not None else 99
    if twice_daily:
      # Providers may use the same timestamp for both periods. Use HA's explicit flag.
      distance = 0 if entry.get("is_daytime") is True else 1
    if distance <= bucket["midday_distance"]:
      bucket["midday_distance"] = distance
      bucket["condition"] = entry.get("condition")
      bucket["icon"] = entry.get("icon")
      bucket["datetime"] = local_dt.isoformat() if local_dt is not None else entry.get("datetime")

  built: List[Dict[str, Any]] = []
  for forecast_day in sorted(buckets.keys()):
    bucket = buckets[forecast_day]
    out: Dict[str, Any] = {
      "date_local": forecast_day.isoformat(),
      "datetime": bucket["datetime"] or forecast_day.isoformat(),
    }
    if bucket["condition"] is not None:
      out["condition"] = bucket["condition"]
    if bucket["icon"] is not None:
      out["icon"] = bucket["icon"]
    if bucket["high"] is not None:
      out["temperature"] = round(bucket["high"], 1)
    if bucket["low"] is not None:
      out["templow"] = round(bucket["low"], 1)
    if bucket["has_precipitation"]:
      out["precipitation"] = round(bucket["precipitation_total"], 1)
    if bucket["has_probability"]:
      out["precipitation_probability"] = int(round(bucket["precipitation_probability_max"]))
    built.append(out)

  return built


def _compact_daily_forecast(daily_forecast: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
  compact: List[Dict[str, Any]] = []
  for entry in daily_forecast[:FORECAST_DAILY_LIMIT]:
    if not isinstance(entry, dict):
      continue

    out: Dict[str, Any] = {}
    local_day = _forecast_entry_local_date(entry)
    if local_day is not None:
      out["date_local"] = local_day.isoformat()
      out["datetime"] = entry.get("datetime") or local_day.isoformat()
    elif isinstance(entry.get("date_local"), str):
      out["date_local"] = entry["date_local"]
      if entry.get("datetime") is not None:
        out["datetime"] = entry.get("datetime")
    elif entry.get("datetime") is not None:
      out["datetime"] = entry.get("datetime")

    for key in ("condition", "icon", "temperature", "precipitation", "precipitation_probability"):
      value = entry.get(key)
      if value is not None:
        out[key] = value

    for low_key in ("templow", "temperature_low", "temp_low", "low"):
      value = entry.get(low_key)
      if value is not None:
        out["templow"] = value
        break

    if out:
      compact.append(out)

  return compact


def _compact_hourly_forecast(hourly_forecast: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
  compact: List[Dict[str, Any]] = []
  for entry in hourly_forecast[:FORECAST_HOURLY_PAYLOAD_LIMIT]:
    if not isinstance(entry, dict):
      continue
    out: Dict[str, Any] = {}
    local_dt = _forecast_entry_local_datetime(entry)
    if local_dt is not None:
      out["d"] = local_dt.date().isoformat()
      out["h"] = int(local_dt.hour)
      condition = entry.get("condition")
      if isinstance(condition, str) and condition.strip():
        out["c"] = condition.strip()
      else:
        icon = entry.get("icon")
        if isinstance(icon, str) and icon.strip():
          out["i"] = icon.strip()
    temperature = entry.get("temperature")
    if temperature is not None:
      out["t"] = temperature
    precipitation = entry.get("precipitation")
    if precipitation is not None:
      out["p"] = precipitation
    precipitation_probability = entry.get("precipitation_probability")
    if precipitation_probability is not None:
      out["pp"] = precipitation_probability
    if out:
      compact.append(out)
  return compact


def _weather_sun(hass: HomeAssistant, payload: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
  """Local sun times from today through the last forecast day (sun_times.py)."""
  latitude = hass.config.latitude
  longitude = hass.config.longitude
  if latitude is None or longitude is None or (latitude == 0 and longitude == 0):
    return None  # Home Assistant has no home location.
  forecast_days = [entry.get("date_local") for entry in payload.get("forecast") or []
                   if isinstance(entry, dict)]
  forecast_days += [entry.get("d") for entry in payload.get("forecast_hourly") or []
                    if isinstance(entry, dict)]

  def event(kind: str, day: date) -> Optional[datetime]:
    # Works from the configured location, also without the sun integration.
    moment = get_astral_event_date(hass, kind, day)
    return dt_util.as_local(moment) if moment is not None else None

  try:
    return sun_entries(sun_days(dt_util.now().date(), forecast_days), event, latitude)
  except Exception:
    _LOGGER.debug("HomeTiles Bridge could not compute the sun times", exc_info=True)
    return None


def _try_parse_json(payload: str) -> Any:
  try:
    return json.loads(payload)
  except (ValueError, TypeError):
    return None


def _normalise_command(value: Any) -> Optional[str]:
  if value is None:
    return None
  text = str(value).strip().lower()
  if not text:
    return None
  if text in ("on", "off", "toggle"):
    return text
  if text in ("1", "true", "yes"):
    return "on"
  if text in ("0", "false", "no"):
    return "off"
  return None


def _normalise_media_command(value: Any) -> Optional[str]:
  if value is None:
    return None
  text = str(value).strip().lower().replace("-", "_")
  if not text:
    return None
  return MEDIA_COMMAND_ALIASES.get(text)


def _parse_simple_command(payload: str) -> Tuple[Optional[str], Optional[str]]:
  text = (payload or "").strip()
  if not text:
    return None, None
  if " " in text:
    first, rest = text.split(None, 1)
    if "." in first and rest.strip():
      return first.strip(), rest.strip()
  for separator in (":", "="):
    if separator in text:
      left, right = text.split(separator, 1)
      if "." in left.strip() and right.strip():
        return left.strip(), right.strip()
  return None, text


def _extract_light_service_data(payload: Dict[str, Any]) -> Dict[str, Any]:
  data: Dict[str, Any] = {}
  for key in LIGHT_SERVICE_FIELDS:
    if key in payload and payload[key] is not None:
      data[key] = payload[key]
  return data


def _coerce_int(value: Any, default: int, minimum: int, maximum: int) -> int:
  try:
    result = int(value)
  except (TypeError, ValueError):
    result = default
  if result < minimum:
    return minimum
  if result > maximum:
    return maximum
  return result


def _coerce_float(value: Any) -> Optional[float]:
  if isinstance(value, bool):
    return None
  try:
    return float(str(value).strip().replace(",", "."))
  except (TypeError, ValueError):
    return None


def _coerce_bool(value: Any) -> Optional[bool]:
  if isinstance(value, bool):
    return value
  if value is None:
    return None
  text = str(value).strip().lower()
  if text in ("1", "true", "yes", "on"):
    return True
  if text in ("0", "false", "no", "off"):
    return False
  return None


def _normalise_topic(value: Optional[str], default: str) -> str:
  result = (value or "").strip() or default
  while result.endswith("/"):
    result = result[:-1]
  return result or default


def _fallback_icon_from_state(state: State) -> Optional[str]:
  if not state:
    return None
  entity_id = state.entity_id or ""
  domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
  attrs = state.attributes or {}
  device_class = str(attrs.get("device_class") or "").strip().lower()
  unit = str(attrs.get("unit_of_measurement") or "").strip()
  unit_norm = unit.lower().replace(" ", "")

  def _battery_icon_from_state() -> Optional[str]:
    raw = attrs.get("battery_level")
    if raw is None:
      raw = state.state
    if raw is None:
      return None
    if isinstance(raw, str):
      raw = raw.strip()
      if raw.endswith("%"):
        raw = raw[:-1].strip()
    try:
      level = float(raw)
    except (TypeError, ValueError):
      return None
    if level < 0:
      level = 0
    if level >= 95:
      return "mdi:battery"
    bucket = int(level // 10) * 10
    if bucket <= 0:
      bucket = 10
    if bucket >= 100:
      return "mdi:battery"
    return f"mdi:battery-{bucket}"

  if domain == "light":
    return "mdi:lightbulb"
  if domain == "switch":
    return "mdi:toggle-switch"
  if domain == "cover":
    return cover_component_icon(device_class, state.state)
  if domain == "scene":
    return "mdi:palette"
  if domain == "media_player":
    if device_class == "speaker":
      return "mdi:speaker"
    return "mdi:television"

  if domain == "sensor":
    is_battery_like = device_class == "battery"
    if not is_battery_like and unit_norm in {"%", "percent", "percentage"}:
      name = str(attrs.get("friendly_name") or state.name or "").lower()
      if "battery" in name or "batterie" in name or "soc" in entity_id:
        is_battery_like = True
    if is_battery_like:
      icon = _battery_icon_from_state()
      if icon:
        return icon
      return "mdi:battery"
    device_class_icons = {
      "temperature": "mdi:thermometer",
      "humidity": "mdi:water-percent",
      "power": "mdi:flash",
      "apparent_power": "mdi:flash",
      "voltage": "mdi:flash",
      "current": "mdi:flash",
      "energy": "mdi:lightning-bolt",
      "pressure": "mdi:gauge",
    }
    if device_class in device_class_icons:
      return device_class_icons[device_class]

    if unit_norm in {"°c", "°f", "c", "f", "degc", "degf"}:
      return "mdi:thermometer"
    if unit_norm in {"w", "kw", "mw", "va", "kva", "mva"}:
      return "mdi:flash"
    if unit_norm in {"wh", "kwh", "mwh"}:
      return "mdi:lightning-bolt"

  return None


def _normalize_mdi_icon_value(icon: Any) -> Optional[str]:
  if not isinstance(icon, str):
    return None
  icon = icon.strip()
  if not icon:
    return None
  # Accept standard MDI prefixes (mdi:home, mdi-home) or bare icon names.
  if ":" in icon and not icon.startswith("mdi:"):
    return None
  if icon.startswith("mdi-"):
    return "mdi:" + icon[4:]
  return icon


_ENERGY_CATEGORY_ICONS = {
  "solar": "mdi:solar-power",
  "grid": "mdi:transmission-tower",
  "battery": "mdi:battery-charging",
  "gas": "mdi:fire",
  "water": "mdi:water",
  "device_water": "mdi:water",
}


def _energy_source_icon(entry: Dict[str, Any]) -> str:
  """The icon the panel's Energy tiles give a source (energySourceIcon in the
  firmware): its category's, costs the currency's."""
  entity = str(entry.get("id") or "").lower()
  unit = str(entry.get("unit") or "").strip().lower()
  if entity.endswith("_cost") or unit in ("eur", "euro"):
    return "mdi:currency-eur"
  return _ENERGY_CATEGORY_ICONS.get(str(entry.get("category") or "").strip().lower(), "mdi:lightning-bolt")


def _extract_mdi_icon(state: State, hass: Optional[HomeAssistant] = None) -> Optional[str]:
  """The entity icon in Home Assistant's order: the user's registry icon, the
  icon attribute, the integration's icon translation, the Bridge's own
  device-class rules (battery level), then the domain's icon translation."""
  if not state:
    return None
  icon = ""
  registry_entry = None
  if hass:
    try:
      registry_entry = er.async_get(hass).async_get(state.entity_id)
      icon = getattr(registry_entry, "icon", None) if registry_entry else ""
    except Exception:
      icon = ""
  if not icon:
    raw_icon = state.attributes.get("icon")
    icon = raw_icon.strip() if isinstance(raw_icon, str) else ""
  if not icon and hass:
    icon = entity_icons.cached_entity_icon(hass, state, registry_entry) or ""
  if not icon:
    icon = _fallback_icon_from_state(state)
  if not icon and hass:
    icon = entity_icons.cached_component_icon(hass, state) or ""
  return _normalize_mdi_icon_value(icon)


def _extract_media_player_mdi_icon(state: State, hass: Optional[HomeAssistant] = None) -> Optional[str]:
  """Return the entity icon for media players, not the playback-state icon."""
  if not state:
    return None

  raw_icon = state.attributes.get("icon")
  icon = _normalize_mdi_icon_value(raw_icon)
  if icon:
    return icon

  if hass:
    try:
      registry_entry = er.async_get(hass).async_get(state.entity_id)
    except Exception:
      registry_entry = None
    icon = _normalize_mdi_icon_value(getattr(registry_entry, "icon", None))
    if icon:
      return icon
    # The integration's default icon, never one of its playback states.
    icon = _normalize_mdi_icon_value(
      entity_icons.cached_entity_icon(hass, state, registry_entry, use_state=False))
    if icon:
      return icon

  return _fallback_icon_from_state(state)


def _normalize_weather_value(value: Any) -> Any:
  if isinstance(value, datetime):
    try:
      return dt_util.as_utc(value).isoformat()
    except Exception:
      return value.isoformat()
  if isinstance(value, date):
    return value.isoformat()
  return value


def _sanitize_forecast_list(value: Any) -> Optional[List[Dict[str, Any]]]:
  if not isinstance(value, list):
    return None
  cleaned: List[Dict[str, Any]] = []
  for item in value:
    if not isinstance(item, dict):
      continue
    out: Dict[str, Any] = {}
    for key, val in item.items():
      if val is None:
        continue
      out[key] = _normalize_weather_value(val)
    if out:
      cleaned.append(out)
  return cleaned if cleaned else None


_WEATHER_ICON_MAP = {
  "clear-night": "mdi:weather-night",
  "cloudy": "mdi:weather-cloudy",
  "exceptional": "mdi:alert-circle-outline",
  "fog": "mdi:weather-fog",
  "hail": "mdi:weather-hail",
  "lightning": "mdi:weather-lightning",
  "lightning-rainy": "mdi:weather-lightning-rainy",
  "partlycloudy": "mdi:weather-partly-cloudy",
  "pouring": "mdi:weather-pouring",
  "rainy": "mdi:weather-rainy",
  "snowy": "mdi:weather-snowy",
  "snowy-rainy": "mdi:weather-snowy-rainy",
  "sunny": "mdi:weather-sunny",
  "windy": "mdi:weather-windy",
  "windy-variant": "mdi:weather-windy-variant",
}


def _weather_icon_name(icon: Any) -> Optional[str]:
  """A weather icon the panel can draw. Some integrations put their own code
  there (QWeather "102", HomeTiles #216): None, so the condition gives the icon."""
  icon = _normalize_mdi_icon_value(icon)
  return icon if icon and icon.startswith(("mdi:", "weather-")) else None


def _apply_forecast_icons(forecast: List[Dict[str, Any]]) -> None:
  for entry in forecast:
    if not isinstance(entry, dict):
      continue
    if _weather_icon_name(entry.get("icon")):
      continue
    entry.pop("icon", None)
    condition = entry.get("condition") or entry.get("state")
    if not isinstance(condition, str):
      continue
    key = condition.strip().lower()
    if key in _WEATHER_ICON_MAP:
      entry["icon"] = _WEATHER_ICON_MAP[key]


def _extract_forecast_from_result(result: Any, entity_id: str) -> Optional[List[Dict[str, Any]]]:
  if isinstance(result, list):
    return result
  if not isinstance(result, dict):
    return None
  if isinstance(result.get("forecast"), list):
    return result.get("forecast")
  entry = result.get(entity_id) or result.get(entity_id.lower()) or result.get(entity_id.upper())
  if isinstance(entry, list):
    return entry
  if isinstance(entry, dict):
    if isinstance(entry.get("forecast"), list):
      return entry.get("forecast")
    if isinstance(entry.get("forecasts"), list):
      return entry.get("forecasts")
  return None


def _weather_icon_from_state(state: State, hass: Optional[HomeAssistant] = None) -> Optional[str]:
  if not state:
    return None
  icon = _weather_icon_name(_extract_mdi_icon(state, hass))
  if icon:
    return icon
  attrs = state.attributes or {}
  condition = attrs.get("condition") or state.state
  if isinstance(condition, str):
    key = condition.strip().lower()
    if key in _WEATHER_ICON_MAP:
      return _WEATHER_ICON_MAP[key]
  return None


def _extract_media_player_payload(state: State, hass: Optional[HomeAssistant] = None) -> Dict[str, Any]:
  attrs = state.attributes or {}
  payload: Dict[str, Any] = {"state": state.state}

  name = state.name
  if isinstance(name, str) and name.strip():
    payload["name"] = name.strip()

  icon = _extract_media_player_mdi_icon(state, hass)
  if isinstance(icon, str) and icon.strip():
    payload["icon"] = icon.strip()

  for key in (
    "app_name",
    "entity_picture",
    "is_volume_muted",
    "media_album_name",
    "media_artist",
    "media_channel",
    "media_image_url",
    "media_duration",
    "media_position",
    "media_position_updated_at",
    "media_title",
    "source",
    "volume_level",
  ):
    if key in attrs and attrs[key] is not None:
      payload[key] = _normalize_weather_value(attrs[key])

  # The Media popup's controls: feature bits, shuffle, repeat, sources, sound
  # modes and the group (media_controls.py).
  payload.update(media_control_fields(attrs))

  for url_key in ("entity_picture", "media_image_url"):
    value = payload.get(url_key)
    if isinstance(value, str) and value.startswith("/") and hass is not None and get_url is not None:
      try:
        base = get_url(hass, prefer_external=False, allow_internal=True, allow_external=True)
      except Exception:  # pragma: no cover - get_url may raise NoURLAvailableError
        base = None
      if isinstance(base, str) and base:
        payload[url_key] = base.rstrip("/") + value

  return payload


def _extract_weather_payload(state: State, hass: Optional[HomeAssistant] = None) -> Dict[str, Any]:
  attrs = state.attributes or {}
  payload: Dict[str, Any] = {"state": state.state}

  name = state.name
  if isinstance(name, str) and name.strip():
    payload["name"] = name.strip()

  icon = _weather_icon_from_state(state, hass)
  if isinstance(icon, str) and icon.strip():
    payload["icon"] = icon.strip()

  for key in (
    "temperature",
    "apparent_temperature",
    "dew_point",
    "humidity",
    "pressure",
    "wind_speed",
    "wind_bearing",
    "wind_gust_speed",
    "visibility",
    "ozone",
    "uv_index",
    "cloud_coverage",
    "precipitation",
    "precipitation_probability",
  ):
    if key in attrs and attrs[key] is not None:
      payload[key] = _normalize_weather_value(attrs[key])

  units: Dict[str, Any] = {}
  for unit_key, unit_name in (
    ("temperature_unit", "temperature"),
    ("pressure_unit", "pressure"),
    ("wind_speed_unit", "wind_speed"),
    ("visibility_unit", "visibility"),
    ("precipitation_unit", "precipitation"),
  ):
    unit_val = attrs.get(unit_key)
    if unit_val:
      units[unit_name] = unit_val
  if units:
    payload["units"] = units

  attribution = attrs.get("attribution")
  if isinstance(attribution, str) and attribution.strip():
    payload["attribution"] = attribution.strip()

  forecast = _sanitize_forecast_list(attrs.get("forecast"))
  if forecast:
    _apply_forecast_icons(forecast)
    if len(forecast) > FORECAST_DAILY_LIMIT:
      forecast = forecast[:FORECAST_DAILY_LIMIT]
    payload["forecast"] = forecast

  return payload


async def _async_process_bridge_config(
  hass: HomeAssistant,
  payload: Dict[str, Any],
  *,
  topic: Optional[str] = None,
  raw_payload: Any = None,
  retained: bool = False,
) -> None:
  try:
    data = _payload_to_entry_data(payload)
  except ValueError as err:
    _LOGGER.warning("HomeTiles Bridge ignored configuration payload (%s)", err)
    return

  device_id = data.get(CONF_DEVICE_ID)
  if topic is not None and not announcement_matches_topic(topic, device_id):
    # Every panel announces under its own id; anything else is a forgery or
    # a stray message and must not reach another panel's entry.
    if _announcement_log_due(hass, "topic"):
      _LOGGER.warning(
        "HomeTiles Bridge ignored an announcement for another device id on %s", topic,
      )
    return
  entry = _find_entry_by_device_id(hass, device_id)

  if entry and entry.source == config_entries.SOURCE_IGNORE:
    # The user ignored this panel's discovery card: store nothing for it.
    return

  if entry:
    if not _announcement_trusted(hass, entry, data, topic, raw_payload):
      return
    runtime_sensor_ids = _runtime_managed_sensor_entity_ids(hass, entry, data)
    data[CONF_SENSORS] = filter_runtime_sensor_entities(
      data.get(CONF_SENSORS, []), runtime_sensor_ids
    )
    existing, cleaned_options, data_cleaned, options_cleaned, removed_count = (
      clean_stored_sensor_selections(
        entry.data, entry.options, CONF_SENSORS, runtime_sensor_ids
      )
    )
    # Geraet ist bereits verbunden - trotzdem pruefen, ob die Firmware jetzt
    # Geraetename/Hersteller/Modell mitliefert, die beim urspruenglichen
    # Verbinden noch fehlten (z.B. nach einem Firmware-Update). Ein vom Nutzer
    # manuell gesetzter Wert (siehe entry_device_name()) bleibt unangetastet,
    # da hier nur echte Luecken aufgefuellt werden, nie Bestehendes ueberschrieben.
    changed = data_cleaned or options_cleaned
    for key in (CONF_MANUFACTURER, CONF_MODEL, CONF_DEVICE_NAME):
      if not existing.get(key) and data.get(key):
        existing[key] = data[key]
        changed = True
    # Gleiches Prinzip fuer Entity-/Szenen-Zuordnungen: ein per Zeroconf VOR
    # dem ersten MQTT-Connect erzeugter Eintrag hat hier noch nichts (siehe
    # async_step_zeroconf_confirm in config_flow.py), waehrend der Nutzer auf
    # dem Panel selbst (handleSaveBridge) schon vorher etwas eingerichtet
    # haben kann. Ohne dieses Nachtragen wuerde genau dieser Fall die bereits
    # gemachte Konfiguration beim ersten echten Connect stillschweigend
    # verwerfen, weil sonst nur der Erstell-Pfad sie uebernimmt.
    access_keys = (CONF_LOCKS, CONF_ALARM_PANELS) if entry_pairing_key(entry) else ()
    for key in (
      CONF_SENSORS, CONF_BINARY_SENSORS, CONF_WEATHERS, CONF_LIGHTS, CONF_SWITCHES,
      CONF_MEDIA_PLAYERS, CONF_CLIMATES, CONF_COVERS, CONF_CAMERAS,
      CONF_NUMBERS, CONF_SELECTS, CONF_DATETIMES, CONF_FANS, CONF_VACUUMS,
      CONF_SCENE_MAP,
    ) + access_keys:
      if should_import_feedback_selection(
        existing, cleaned_options, key, data.get(key)
      ):
        existing[key] = data[key]
        changed = True
    # Local hardware belongs to this one panel and is device-announced rather
    # than user-selected. Unlike the shared entity lists above, an explicit
    # empty list must therefore remove channels that disappeared from firmware.
    # If the field is absent (older firmware), keep the last known list.
    for key, missing in ((CONF_LOCAL_IO, None), (CONF_LOCAL_DEVICES, [])):
      if key in data and existing.get(key, missing) != data[key]:
        existing[key] = data[key]
        changed = True
    if CAPABILITIES in data and existing.get(CAPABILITIES) != data[CAPABILITIES]:
      existing[CAPABILITIES] = data[CAPABILITIES]
      changed = True
    if changed:
      if removed_count:
        _LOGGER.info(
          "HomeTiles Bridge removed %s stale runtime sensor selection(s) from %s",
          removed_count,
          entry.entry_id,
        )
      _LOGGER.info("HomeTiles Bridge updated device metadata for %s", device_id)
      # The integration's regular update listener reloads the entry, so new or
      # removed local-I/O platform entities appear without a manual restart.
      update: Dict[str, Any] = {"data": existing}
      if options_cleaned:
        update["options"] = cleaned_options
      hass.config_entries.async_update_entry(entry, **update)
    return

  link_only = hass.data.get(DOMAIN, {}).get(DATA_LINK_ONLY)
  if link_only and not retained:
    # Sent just now: the panel is on MQTT again, its card is real.
    link_only.discard(str(device_id).upper())

  fallback = _find_entry_by_base(hass, data.get(CONF_BASE_TOPIC))
  if fallback and not _may_adopt_entry(fallback, device_id):
    # The base topic belongs to another panel; do not take over its entry.
    _LOGGER.debug(
      "HomeTiles Bridge ignored device %s: base topic already used by %s",
      device_id,
      fallback.title,
    )
    return
  if fallback:
    if entry_pairing_key(fallback) and not _announcement_trusted(
      hass, fallback, data, topic, raw_payload,
    ):
      return
    # Any MQTT client can announce this base topic, so binding a panel to an
    # existing entry waits for the user (config_flow adopt_confirm step).
    data[DISCOVERY_ADOPT_ENTRY] = fallback.entry_id

  domain_data = hass.data.setdefault(DOMAIN, {"entries": {}})
  limiter = domain_data.get("_discovery_limiter")
  if limiter is None:
    limiter = domain_data["_discovery_limiter"] = DiscoveryLimiter(monotonic)
  if not limiter.allow(device_id, _pending_discovery_flows(hass)):
    # Bounded discovery cards: a flood of forged announcements cannot bury
    # the user in setup cards.
    if _announcement_log_due(hass, "discovery"):
      _LOGGER.warning(
        "HomeTiles Bridge ignored announcements from new panels: too many in a short time",
      )
    return

  _LOGGER.info("HomeTiles Bridge discovered device %s; waiting for confirmation", device_id)
  # A new panel is not paired yet, so it cannot add locks or alarm panels.
  data.pop(CONF_LOCKS, None)
  data.pop(CONF_ALARM_PANELS, None)
  data[CONF_SENSORS] = filter_runtime_sensor_entities(
    data.get(CONF_SENSORS, []),
    _runtime_managed_sensor_entity_ids(hass, None, data),
  )
  if retained:
    data[DISCOVERY_RETAINED] = True
  # Home Assistant shows a discovery card; the entry is created on confirm.
  discovery_flow.async_create_flow(
    hass,
    DOMAIN,
    context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
    data=data,
  )


def _announcement_log_due(hass: HomeAssistant, reason: str, interval: float = 300.0) -> bool:
  """Rate-limit warnings about announcements that anyone on MQTT can send."""
  seen = hass.data.setdefault(DOMAIN, {"entries": {}}).setdefault("_announcement_log", {})
  now = monotonic()
  last = seen.get(reason)
  if last is not None and now - last < interval:
    return False
  seen[reason] = now
  return True


def _announcement_trusted(
  hass: HomeAssistant,
  entry: ConfigEntry,
  data: Dict[str, Any],
  topic: Optional[str],
  raw_payload: Any,
) -> bool:
  """May this announcement update the entry of the panel it names?"""
  pairing_key = entry_pairing_key(entry)
  if pairing_key:
    # A paired panel signs its announcement with its pairing key.
    signature = check_signature(CommandKeys(pairing_key).announce, topic or "", raw_payload)
    if signature != SIGNATURE_VALID:
      if _announcement_log_due(hass, f"signature_{entry.entry_id}"):
        _LOGGER.warning(
          "HomeTiles Bridge ignored an unsigned or wrongly signed announcement for %s; "
          "if the display lost its key, turn encryption off under Configure > Security "
          "and set it up again",
          entry.title,
        )
      return False
  stored = dict(entry.data or {})
  stored.update(entry.options or {})
  entry_base = _normalise_topic(stored.get(CONF_BASE_TOPIC), DEFAULT_BASE)
  if data.get(CONF_BASE_TOPIC) != entry_base:
    # The entry keeps listening on its own base topic; an announcement with
    # another one cannot change its entities or selections.
    if _announcement_log_due(hass, f"base_{entry.entry_id}"):
      _LOGGER.warning(
        "HomeTiles Bridge ignored an announcement for %s with base topic %s instead of %s",
        entry.title, data.get(CONF_BASE_TOPIC), entry_base,
      )
    return False
  return True


def _pending_discovery_flows(hass: HomeAssistant) -> int:
  """Discovery cards of this integration that still wait for the user."""
  flow_manager = getattr(hass.config_entries, "flow", None)
  progress = getattr(flow_manager, "async_progress_by_handler", None)
  if progress is None:
    return 0
  source = config_entries.SOURCE_INTEGRATION_DISCOVERY
  try:
    flows = progress(DOMAIN, match_context={"source": source})
  except TypeError:
    flows = [
      flow for flow in progress(DOMAIN)
      if (flow.get("context") or {}).get("source") == source
    ]
  # Pairing cards are limited by pairing.py, not by the panel announcements.
  return len([
    flow for flow in flows
    if not str((flow.get("context") or {}).get("unique_id") or "").startswith(PAIRING_UNIQUE_ID_PREFIX)
  ])


def _panel_pairing(hass: HomeAssistant, entry_id: str, base_topic: str) -> PanelPairing:
  """The pairing state of one entry; kept in hass.data across reloads."""
  store = hass.data.setdefault(DOMAIN, {"entries": {}}).setdefault("_pairing", {})
  pairing = store.get(entry_id)
  if pairing is None or pairing.base_topic != base_topic:
    pairing = store[entry_id] = PanelPairing(base_topic, clock=monotonic)
  return pairing


def _payload_to_entry_data(payload: Dict[str, Any]) -> Dict[str, Any]:
  device_id = payload.get("device_id")
  if not device_id:
    raise ValueError("missing_device_id")

  base = _normalise_topic(payload.get("base_topic"), DEFAULT_BASE)
  prefix = _normalise_topic(payload.get("ha_prefix"), DEFAULT_PREFIX)

  sensors_raw = payload.get("configured_sensors", payload.get("sensors")) or []
  if not isinstance(sensors_raw, list):
    raise ValueError("invalid_sensors")
  sensors = [str(item).strip() for item in sensors_raw if str(item).strip()]

  binary_sensors_raw = payload.get(CONF_BINARY_SENSORS) or []
  if not isinstance(binary_sensors_raw, list):
    raise ValueError("invalid_binary_sensors")
  binary_sensors = [
    str(item).strip() for item in binary_sensors_raw if str(item).strip()
  ]
  if any(not entity_id.startswith("binary_sensor.") for entity_id in binary_sensors):
    raise ValueError("invalid_binary_sensors")

  weathers_raw = payload.get("weathers") or []
  if not isinstance(weathers_raw, list):
    raise ValueError("invalid_weathers")
  weathers = [str(item).strip() for item in weathers_raw if str(item).strip()]
  legacy_weathers, sensors = _split_weather_entities(sensors)
  legacy_binary_sensors, sensors = split_binary_sensor_entities(sensors)
  binary_sensors = _unique_entities(binary_sensors + legacy_binary_sensors)
  weathers = _unique_entities(weathers + legacy_weathers)

  # A panel must not add entities of other domains to the shared lists.
  lights = panel_entity_list(payload.get("lights"), CONF_LIGHTS)
  switches = panel_entity_list(payload.get("switches"), CONF_SWITCHES)
  media_players = panel_entity_list(payload.get("media_players"), CONF_MEDIA_PLAYERS)
  climates = panel_entity_list(payload.get("climates"), CONF_CLIMATES)
  fans = panel_entity_list(payload.get(CONF_FANS), CONF_FANS)
  vacuums = panel_entity_list(payload.get(CONF_VACUUMS), CONF_VACUUMS)
  # Imported only from a paired panel (_async_process_bridge_config).
  locks = panel_entity_list(payload.get(CONF_LOCKS), CONF_LOCKS)
  alarm_panels = panel_entity_list(payload.get(CONF_ALARM_PANELS), CONF_ALARM_PANELS)

  covers_raw = payload.get("covers") or []
  if not isinstance(covers_raw, list):
    raise ValueError("invalid_covers")
  covers = [str(item).strip() for item in covers_raw if str(item).strip()]
  if any(not entity_id.startswith("cover.") for entity_id in covers):
    raise ValueError("invalid_covers")

  cameras = panel_entity_list(payload.get("cameras"), CONF_CAMERAS)

  scene_map_raw = payload.get("scene_map") or {}
  if not isinstance(scene_map_raw, dict):
    raise ValueError("invalid_scene_map")
  scene_map: Dict[str, str] = {}
  for alias, entity in scene_map_raw.items():
    # Scene tiles only run scenes, scripts and buttons; drop anything else.
    if not alias or entity_domain(entity) not in ACTION_DOMAINS:
      continue
    scene_map[str(alias).lower()] = str(entity)

  manufacturer = str(payload.get("manufacturer") or "").strip()
  model = str(payload.get("model") or "").strip()
  device_name = str(payload.get("device_name") or "").strip()

  data = {
    CONF_DEVICE_ID: device_id,
    CONF_BASE_TOPIC: base,
    CONF_HA_PREFIX: prefix,
    CONF_SENSORS: sensors,
    CONF_BINARY_SENSORS: binary_sensors,
    CONF_WEATHERS: weathers,
    CONF_LIGHTS: lights,
    CONF_SWITCHES: switches,
    CONF_MEDIA_PLAYERS: media_players,
    CONF_CLIMATES: climates,
    CONF_COVERS: covers,
    CONF_CAMERAS: cameras,
    CONF_FANS: fans,
    CONF_VACUUMS: vacuums,
    CONF_LOCKS: locks,
    CONF_ALARM_PANELS: alarm_panels,
    CONF_SCENE_MAP: scene_map,
  }
  for key, domains in EDITABLE_LISTS.items():
    if key in payload:
      data[key] = editable_selection(payload[key], domains)
  if manufacturer:
    data[CONF_MANUFACTURER] = manufacturer
  if model:
    data[CONF_MODEL] = model
  if device_name:
    data[CONF_DEVICE_NAME] = device_name
  if CAPABILITIES in payload:
    data[CAPABILITIES] = normalise_capabilities(payload[CAPABILITIES])
  if CONF_LOCAL_IO in payload:
    local_io_raw = payload.get(CONF_LOCAL_IO)
    if local_io_raw is None:
      raise ValueError("invalid_local_io")
    data[CONF_LOCAL_IO] = normalise_local_io(local_io_raw)
    # Firmware before v0.9.12 has none: a panel set back to it loses them.
    data[CONF_LOCAL_DEVICES] = normalise_local_devices(payload.get(CONF_LOCAL_DEVICES))
  return data


def _find_entry_by_device_id(hass: HomeAssistant, device_id: Optional[str]) -> Optional[ConfigEntry]:
  if not device_id:
    return None
  for entry in panel_entries(hass):
    if entry.data.get(CONF_DEVICE_ID) == device_id or entry.unique_id == device_id:
      return entry
  return None


def _may_adopt_entry(entry: ConfigEntry, device_id: Optional[str]) -> bool:
  """Only a manual entry without a panel, or a pre-v0.3.1 tab5_lvgl_XXXX
  entry with the same MAC suffix, may be adopted by an announcing panel."""
  bound = str(entry.data.get(CONF_DEVICE_ID) or entry.unique_id or "")
  if not bound:
    return True
  return (
    len(bound) == 14 and bound.startswith("tab5_lvgl_")
    and str(device_id or "").upper().endswith(bound[-4:].upper())
  )


def _find_entry_by_base(hass: HomeAssistant, base_topic: Optional[str]) -> Optional[ConfigEntry]:
  if not base_topic:
    return None
  for entry in panel_entries(hass):
    if entry.data.get(CONF_BASE_TOPIC) == base_topic:
      return entry
  return None


def _entry_title(data: Dict[str, Any]) -> str:
  device_name = data.get(CONF_DEVICE_NAME)
  if device_name:
    return device_name
  device_id = data.get(CONF_DEVICE_ID)
  if device_id:
    suffix = device_id[-4:].upper()
    return f"Panel {suffix}"
  return "HomeTiles Panel"
