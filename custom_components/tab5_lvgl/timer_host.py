"""Home Assistant's timers on a panel (voice_timers.py).

PanelTimersMixin holds what a panel's timers need on the Bridge: it registers
the panel's device for Home Assistant's timer events, passes the timers, the
Timer sound and the Timer volume on, handles the panel's requests (start,
pause, resume, cancel, extend, play the own sound) and plays the own sound
on the speakers of the panel's Audio page (sound_targets.py). The Assist
satellite uses it (assist_satellite.py). A panel without a microphone (the
ESP32-S3 boards) has no satellite: firmware that announces the "timers"
capability gets a PanelTimerHost instead (user 2026-12-12).

Firmware that announces "timer_settings" keeps the timer's sound and volume
on its own Audio page (user 2026-12-13): it gets the list of the user's own
sounds instead of the Timer sound and Timer volume, and names the file and
its boost when it asks to play one.
"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import link_mqtt as mqtt
from . import speaker
from . import voice_timers
from .assist import async_publish_assist_command
from .capabilities import merged_capabilities_data, supports
from .command_channel import entry_pairing_key
from .const import DOMAIN
from .device_helpers import state_topic
from .local_camera import RateLimitedWarnings, parse_connected
from .sound_targets import SoundTargets, chime_level, own_sound_path

_LOGGER = logging.getLogger(__name__)

# The panel subscribes to its commands right after it connected.
TIMER_CONNECT_DELAY_S = 3.0
_WARNING_INTERVAL_S = 300.0
# Panels without a satellite: their PanelTimerHost by entry id.
TIMER_HOSTS_KEY = "timer_hosts"


class PanelTimersMixin:
    """A panel's timers; the class provides hass, _entry_id, _base, _paired,
    _warnings, _panel_online, _speaker_streams, _timers, _timer_unregister,
    _timer_device_id, _timer_connect_task and _timer_device()."""

    def _timer_device(self) -> str | None:
        raise NotImplementedError

    async def _async_speak_timer_done(self, timer_id: str) -> None:
        """Only the satellite can say which timer is done."""
        return None

    def _timer_connect_delay_s(self) -> float:
        return TIMER_CONNECT_DELAY_S

    def _timer_manager(self):
        """Home Assistant's timer manager; None without the intent integration."""
        try:
            from homeassistant.components.intent import TIMER_DATA
        except ImportError:
            return None
        data = getattr(self.hass, "data", None)
        return data.get(TIMER_DATA) if isinstance(data, dict) else None

    @callback
    def _register_timer_handler(self) -> None:
        device_id = self._timer_device()
        if not device_id or self._timer_manager() is None:
            _LOGGER.debug("HomeTiles timers for %s not registered: no intent integration or device",
                          self._base)
            return
        from homeassistant.components.intent import async_register_timer_handler

        self._timer_device_id = device_id
        self._timer_unregister = async_register_timer_handler(
            self.hass, device_id, self.handle_timer_event)
        # Timers this panel started before a reload or Bridge update.
        self._timers.seed(getattr(self._timer_manager(), "timers", None), device_id)

    @callback
    def handle_timer_event(self, event_type, timer) -> None:
        """Home Assistant's timer events for this panel (the intent integration)."""
        send = self._timers.handle_event(event_type, timer)
        if send == "list":
            self.hass.async_create_task(self._async_send_timers())
        elif send == "done":
            self.hass.async_create_task(self._async_send_timer_command(
                voice_timers.build_done_command(timer)))

    def timer_sound_option(self) -> str:
        sounds = self.hass.data.get(DOMAIN, {}).get(voice_timers.TIMER_SOUNDS_KEY, {})
        return sounds.get(self._entry_id) or voice_timers.DEFAULT_SOUND

    def timer_volume(self) -> int:
        volumes = self.hass.data.get(DOMAIN, {}).get(voice_timers.TIMER_VOLUMES_KEY, {})
        return voice_timers.clamp_volume(volumes.get(self._entry_id, voice_timers.DEFAULT_VOLUME))

    def _panel_keeps_timer_settings(self) -> bool:
        return getattr(self, "_timer_settings", False) is True

    async def async_send_timer_sound(self) -> bool:
        """The finished-timer sound and volume (Timer sound, Timer volume),
        for firmware without its own Timer settings."""
        if self._panel_online is not True or self._panel_keeps_timer_settings():
            return False  # Sent on the next connect; or kept by the panel.
        return await self._async_send_timer_command(voice_timers.build_sound_command(
            voice_timers.panel_sound(self.timer_sound_option()), self.timer_volume()))

    async def async_send_timer_files(self) -> bool:
        """The user's own sounds for a panel that keeps its Timer settings."""
        if self._panel_online is not True or not self._panel_keeps_timer_settings():
            return False
        directory = self.hass.config.path(*voice_timers.SOUNDS_DIR)
        files = await self.hass.async_add_executor_job(voice_timers.list_sound_files, directory)
        return await self._async_send_timer_command(voice_timers.build_files_command(files))

    async def _async_send_timers(self) -> bool:
        if self._panel_online is not True:
            return False  # Sent on the next connect.
        return await self._async_send_timer_command(
            voice_timers.build_timers_command(self._timers.timers()))

    @callback
    def _schedule_timer_state(self) -> None:
        # One pending send per panel; a newer connect replaces it.
        if self._timer_connect_task is not None:
            self._timer_connect_task.cancel()
        self._timer_connect_task = self.hass.async_create_background_task(
            self._async_send_timer_state(), f"hometiles_timers_{self._entry_id}")

    async def _async_send_timer_state(self) -> None:
        # The panel subscribes to its commands right after it connected.
        await asyncio.sleep(self._timer_connect_delay_s())
        if self._panel_online is not True:
            return
        if self._panel_keeps_timer_settings():
            await self.async_send_timer_files()
        else:
            await self.async_send_timer_sound()
        await self._async_send_timers()

    async def _async_send_timer_command(self, payload: str) -> bool:
        try:
            sent = await self._async_send_assist(payload)
        except Exception:  # noqa: BLE001 - the next change or connect sends again
            _LOGGER.debug("HomeTiles timers for %s not sent", self._base, exc_info=True)
            sent = False
        if not sent and self._warnings.allow("timers_not_sent", monotonic()):
            _LOGGER.warning("HomeTiles timers for %s not sent: panel not connected", self._base)
        return sent

    async def _async_handle_timer_request(self, request: dict) -> None:
        op = request["op"]
        manager = self._timer_manager()
        try:
            if op == "files":
                await self.async_send_timer_files()
                return
            if op == "start":
                if manager is None or self._timer_device_id is None:
                    raise HomeAssistantError("timers unavailable")
                manager.start_timer(self._timer_device_id, None, None, request["seconds"],
                                    self.hass.config.language, name=request["name"])
                return
            timer_id = request["id"]
            if op == "speak":
                await self._async_speak_timer_done(timer_id)
                return
            if op == "play_sound":
                await self._async_play_timer_sound(request.get("file"), request.get("boost"))
                return
            # Only this panel's own timers.
            if manager is None or not self._timers.owns(timer_id):
                # A warning, not a debug line: a control that does nothing
                # must say why (user 2026-12-08).
                if self._warnings.allow(f"timer_ignored_{op}", monotonic()):
                    _LOGGER.warning(
                        "HomeTiles timer request %s for %s on %s ignored: %s (known: %s)",
                        op, timer_id, self._base,
                        "no timer manager" if manager is None else "not this panel's timer",
                        ", ".join(str(getattr(timer, "id", "?")) for timer in self._timers.timers())
                        or "none")
                return
            await voice_timers.control_timer(manager, op, timer_id, request.get("seconds"))
        except Exception as err:  # noqa: BLE001 - a lost timer must not break the topic
            if self._warnings.allow(f"timer_{op}", monotonic()):
                _LOGGER.warning("HomeTiles timer request %s on %s failed: %s",
                                op, self._base, err)

    async def _async_play_timer_sound(self, file: str | None = None, boost: int | None = None) -> None:
        """The user's own sound file, decoded by the Bridge for the panel and
        fetched by the media players of the panel's Audio page: the one the
        panel names at its boost, else the Timer sound select's at the Timer
        volume (older firmware)."""
        if file is not None:
            option = file
        else:
            option = self.timer_sound_option()
            if voice_timers.panel_sound(option) != voice_timers.SOUND_BRIDGE:
                return
        bridge = self._bridge()
        targets = self._sound_targets()
        playing = targets.with_role("notify")
        if playing and bridge is not None:
            path = self.hass.config.path(*voice_timers.SOUNDS_DIR, option)
            if await self.hass.async_add_executor_job(voice_timers.sound_file_usable, path):
                for target in playing:
                    level = (chime_level(target.volume, 100, boost) if boost is not None
                             else chime_level(target.volume, self.timer_volume()))
                    await bridge.async_play_on_speaker(target.entity, own_sound_path(option), level)
        if not targets.panel:
            return
        create_stream = getattr(bridge, "async_create_audio_stream", None)
        if not self._speaker_streams or create_stream is None:
            if self._warnings.allow("timer_sound_stream", monotonic()):
                _LOGGER.warning("HomeTiles timer sound %s for %s not played: the panel takes "
                                "no Bridge streams", option, self._base)
            return
        path = self.hass.config.path(*voice_timers.SOUNDS_DIR, option)
        current_url = getattr(bridge, "audio_stream_url", None)
        if current_url is not None and current_url() == path:
            return  # Still playing from the previous round.
        if not await self.hass.async_add_executor_job(voice_timers.sound_file_usable, path):
            if self._warnings.allow("timer_sound_missing", monotonic()):
                _LOGGER.warning("HomeTiles timer sound %s for %s not played: the file is "
                                "missing or too large", option, self._base)
            return
        url = await create_stream(path, speaker.AUDIO_RATE_MUSIC, local=True)
        await speaker.async_publish_audio_command(
            self.hass, bridge, self._paired, self._base,
            speaker.build_play_command(speaker.new_request_id(), url, timer=True), mqtt.async_publish)

    def _bridge(self):
        data = getattr(self.hass, "data", None)
        domain = data.get(DOMAIN, {}) if isinstance(data, dict) else {}
        return domain.get("entries", {}).get(self._entry_id)

    def _sound_targets(self) -> SoundTargets:
        """The speakers of the panel's Audio page (sound_targets.py); a panel
        that sent none plays on its own speaker."""
        targets = getattr(self._bridge(), "sound_targets", None)
        return targets if isinstance(targets, SoundTargets) else SoundTargets()

    async def _async_send_assist(self, payload: str) -> bool:
        # Commands, never retained state; sealed when the panel is paired.
        return await async_publish_assist_command(
            self.hass, self._bridge(), self._paired, self._base, payload, mqtt.async_publish)



class PanelTimerHost(PanelTimersMixin):
    """The timers of a panel without the Assist satellite."""

    def __init__(self, hass: HomeAssistant, entry, base_topic: str, device_id: str | None) -> None:
        self.hass = hass
        self._entry_id = entry.entry_id
        self._base = base_topic
        self._paired = entry_pairing_key(entry) is not None
        self._warnings = RateLimitedWarnings(_WARNING_INTERVAL_S)
        self._panel_online: bool | None = None
        # No speaker of its own: the own timer sound plays on the Audio page's
        # speakers only.
        self._speaker_streams = False
        self._timers = voice_timers.PanelTimers()
        self._timer_unregister = None
        self._timer_device_id: str | None = None
        self._timer_connect_task: asyncio.Task | None = None
        self._device_id = device_id
        self._subscriptions: list = []
        # The panel keeps the timer's sound and volume itself.
        self._timer_settings = supports(merged_capabilities_data(entry), "timer_settings")

    def _timer_device(self) -> str | None:
        return self._device_id

    async def async_start(self) -> None:
        self.hass.data.setdefault(DOMAIN, {}).setdefault(TIMER_HOSTS_KEY, {})[self._entry_id] = self

        async def handle_connected(msg) -> None:
            online = parse_connected(msg.payload)
            if online is None:
                return
            self._panel_online = online
            if online:
                # A panel keeps its timers in RAM: send them on every connect.
                self._schedule_timer_state()

        async def handle_timer_request(msg) -> None:
            request = voice_timers.parse_request(msg.payload)
            if request is None:
                if self._warnings.allow("invalid_timer_request", monotonic()):
                    _LOGGER.warning("HomeTiles timer request ignored for %s: invalid payload", self._base)
                return
            await self._async_handle_timer_request(request)

        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, state_topic(self._base, "connected"), handle_connected, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, voice_timers.assist_timer_topic(self._base), handle_timer_request, qos=0))
        self._register_timer_handler()

    async def async_stop(self) -> None:
        hosts = self.hass.data.get(DOMAIN, {}).get(TIMER_HOSTS_KEY, {})
        if hosts.get(self._entry_id) is self:
            hosts.pop(self._entry_id, None)
        if self._timer_unregister is not None:
            self._timer_unregister()
            self._timer_unregister = None
        if self._timer_connect_task is not None:
            self._timer_connect_task.cancel()
            self._timer_connect_task = None
        self._timers.clear()
        for unsubscribe in self._subscriptions:
            unsubscribe()
        self._subscriptions.clear()


def timer_target(hass: HomeAssistant, entry_id: str):
    """Who passes a panel's timers on: its satellite, else its timer host."""
    from .assist import ASSIST_SATELLITES_KEY  # noqa: PLC0415

    domain = hass.data.get(DOMAIN, {})
    return (domain.get(ASSIST_SATELLITES_KEY, {}).get(entry_id)
            or domain.get(TIMER_HOSTS_KEY, {}).get(entry_id))
