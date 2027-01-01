"""Assist satellite entity for the microphone built into a HomeTiles panel.

Tap to talk: the Bridge picks a session id, asks the panel to capture
(assist.py), feeds the panel's PCM frames into Home Assistant's Assist
pipeline from the speech-to-text stage, asks the panel to stop once voice
activity ended, and plays the spoken answer on the panel's own speaker with
the existing speaker play command (speaker.py), decoded by the Bridge when the
panel takes Bridge streams (audio_stream.py). Only panels that announce the
``audio_input`` capability get the entity.

Wake word: the panel detects microWakeWord models itself and reports them on
``{base}/stat/assist_wake``; the Bridge then runs the same flow as a button
press and passes the word's phrase to the pipeline. The words come from the
panel's retained status; Home Assistant's wake word settings send the
``wake_words`` command.

Timers: the satellite registers the panel for Home Assistant's timer events,
so "set a timer" works on it, and passes the panel's timers on
(voice_timers.py). The panel's controls start, pause, resume, cancel and
extend them; once it rang, Home Assistant says which timer is done.
Announcements: ``assist_satellite.announce`` plays the optional chime and
then the message, one after the other, where the Audio page's Assist answers
play: on the panel's speaker with the same play command (decoded by the
Bridge when the panel takes Bridge streams), and on the media players with
the Assist switch. It returns once the panel reported each file finished, or
after the files' length when only media players play them; a play the panel
never confirmed fails instead of returning. ``start_conversation`` and
``ask_question`` announce first and then start a run without a wake word,
like a button press. Wake words and tap to talk wait while one plays, and a
finished timer is spoken the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from time import monotonic
from urllib.parse import urlsplit

from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
    AssistSatelliteWakeWord,
)
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .assist import (
    ASSIST_SATELLITES_KEY,
    MAX_ACTIVE_WAKE_WORDS,
    AudioSession,
    assist_audio_topic,
    assist_pipeline_select_unique_id,
    assist_satellite_unique_id,
    assist_status_topic,
    assist_vad_select_unique_id,
    assist_wake_topic,
    build_start_command,
    build_stop_command,
    build_mic_command,
    build_wake_words_command,
    new_session_id,
    parse_audio_frame,
    parse_status,
    parse_wake_event,
    wake_choice,
    wake_word_info,
    wake_word_phrase,
)
from .capabilities import merged_capabilities_data, supports
from .command_channel import entry_pairing_key
from .const import DOMAIN
from .device_helpers import entry_base_topic, entry_device_id, entry_device_info, state_topic
from .local_camera import RateLimitedWarnings, parse_connected
from . import speaker
from . import voice_timers
from .timer_host import PanelTimersMixin
from .assist_view import answer_text, build_view_command, heard_text
from .sound_targets import (
    DEFAULT_ANSWER_SECONDS,
    audio_seconds,
    speaker_level,
)

_LOGGER = logging.getLogger(__name__)

_WARNING_INTERVAL_S = 300.0
# The satellite returns to idle when the speaker never reports the answer
# finished (lost status, panel restart).
TTS_FINISH_TIMEOUT_S = 120.0
# An answer only on media players ends this long after its own length: the
# players need a moment to fetch and start it.
ANSWER_START_S = 1.5
ANSWER_AUDIO_TIMEOUT_S = 20.0
# Timers and their sound go to a panel this long after it connected.
TIMER_CONNECT_DELAY_S = 3.0
# The panel names an announcement file in its speaker status once it took
# it: at once for a URL it fetches, once the format arrived for a Bridge
# stream (the panel waits up to 5 s to connect, 5 s for the hello and 20 s
# for the format). Without that, the play was lost or replaced first, and the
# announcement fails instead of waiting.
ANNOUNCE_START_TIMEOUT_S = 15.0
ANNOUNCE_STREAM_START_TIMEOUT_S = 35.0
# A started file that never reports its end fails after this long, so a lost
# status never blocks the automation that announced.
ANNOUNCE_FINISH_TIMEOUT_S = 300.0
# A file only media players play ends after its own length; the Bridge reads
# at most this much of it to find that length.
ANNOUNCE_LENGTH_MAX_BYTES = 4 * 1024 * 1024
ANNOUNCE_LENGTH_FETCH_TIMEOUT_S = 10.0
# Announcement plays given up on (timed out, cancelled): the panel's stop
# has no id, so the Bridge stops one only once the panel names it.
_MAX_ABANDONED_PLAYS = 8
# Home Assistant converts the answer for the panel's decoder (mp3 or wav).
_TTS_OPTIONS = {"preferred_format": "mp3"}

_STOP_EVENTS = frozenset({
    PipelineEventType.STT_VAD_END,
    PipelineEventType.STT_END,
    PipelineEventType.ERROR,
    PipelineEventType.RUN_END,
})


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    # Microphone detection lives on the panel; the Bridge only mirrors the
    # announcement and never starts capture on panels that did not announce it.
    if supports(merged_capabilities_data(entry), "audio_input"):
        async_add_entities([HomeTilesAssistSatellite(entry, entry_base_topic(entry))])


class _PlayWaiter:
    """One announcement file on the panel speaker, until it ended.

    The panel reports the end as an idle status with the file's id. A newer
    play (an Assist answer, the media player) takes over the status id
    without an idle in between, so once the file started, a status for
    another id also ends it. `started` resolves once the panel named the id.
    """

    def __init__(self, future: asyncio.Future, started: asyncio.Future) -> None:
        self.future = future
        self.started_future = started
        self.started = False

    def update(self, request_id: str, status: dict) -> None:
        if status["id"] == request_id:
            self.started = True
            if not self.started_future.done():
                self.started_future.set_result(None)
            # A refused play reports its error without leaving "playing"
            # when something else is still playing.
            if status["state"] == "idle" or status["error"] is not None:
                self.finish(status["error"])
        elif self.started:
            self.finish(None)

    def finish(self, error: str | None) -> None:
        if not self.future.done():
            self.future.set_result(error)


def assist_satellite_for_entry(hass: HomeAssistant, entry_id: str):
    data = getattr(hass, "data", None)
    domain = data.get(DOMAIN, {}) if isinstance(data, dict) else {}
    return domain.get(ASSIST_SATELLITES_KEY, {}).get(entry_id)


class HomeTilesAssistSatellite(PanelTimersMixin, AssistSatelliteEntity):
    """Streams the panel microphone into an Assist pipeline on demand."""

    _attr_has_entity_name = True
    _attr_translation_key = "assist"
    _attr_should_poll = False
    _attr_tts_options = _TTS_OPTIONS
    _attr_supported_features = (AssistSatelliteEntityFeature.ANNOUNCE
                                | AssistSatelliteEntityFeature.START_CONVERSATION)

    def __init__(self, entry: ConfigEntry, base_topic: str) -> None:
        self._entry_id = entry.entry_id
        self._paired = entry_pairing_key(entry) is not None
        self._attr_device_info = entry_device_info(entry)
        self._device_id = entry_device_id(entry)
        self._attr_unique_id = assist_satellite_unique_id(self._device_id)
        self._base = base_topic
        self._session: AudioSession | None = None
        self._run_task: asyncio.Task | None = None
        self._panel_online: bool | None = None
        self._mic_withdrawn = False
        self._tts_started = False
        self._tts_request_id: str | None = None
        # A run showed on the panel's Assist card; its end closes it.
        self._run_viewed = False
        self._tts_timer: asyncio.TimerHandle | None = None
        # The panel's speaker takes Bridge-decoded clips (its retained status).
        self._speaker_streams = False
        # The panel keeps the timer's sound and volume itself (timer_host.py).
        self._timer_settings = supports(merged_capabilities_data(entry), "timer_settings")
        # Announcement files waiting for the panel to finish them, by id.
        self._play_waiters: dict[str, _PlayWaiter] = {}
        # Announcements in progress (chime, message and the wait between):
        # wake words and tap to talk wait for them.
        self._announcing = 0
        self._abandoned_plays: list[str] = []
        # The speaker status' clip and whether it plays (for _abandon_play).
        self._speaker_status_id: str | None = None
        self._speaker_playing = False
        self._warnings = RateLimitedWarnings(_WARNING_INTERVAL_S)
        self._subscriptions = []
        self._attr_available = True
        # Wake words from the panel's retained status (ids).
        self._available_wake_words: list[str] = []
        self._active_wake_words: list[str] = []
        # The chosen word stays while the listen switch is off.
        self._chosen_wake_words: list[str] = []
        self._wake_listen = False
        # This panel's Home Assistant timers (voice_timers.py).
        self._timers = voice_timers.PanelTimers()
        self._timer_unregister = None
        self._timer_device_id: str | None = None
        self._timer_connect_task: asyncio.Task | None = None

    # Assist selects ------------------------------------------------------

    # The select platform may load after this one, so the ids are looked up
    # per run. Without the selects Home Assistant uses its preferred pipeline
    # and default sensitivity.

    def _select_entity_id(self, unique_id: str) -> str | None:
        from homeassistant.helpers import entity_registry as er

        return er.async_get(self.hass).async_get_entity_id("select", DOMAIN, unique_id)

    @property
    def pipeline_entity_id(self) -> str | None:
        return self._select_entity_id(assist_pipeline_select_unique_id(self._device_id))

    @property
    def vad_sensitivity_entity_id(self) -> str | None:
        return self._select_entity_id(assist_vad_select_unique_id(self._device_id))

    # Lifecycle -----------------------------------------------------------

    def _refresh_available(self) -> None:
        # A cleared retained status means the panel withdrew its microphone.
        self._attr_available = self._panel_online is not False and not self._mic_withdrawn

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hass.data.setdefault(DOMAIN, {}).setdefault(
            ASSIST_SATELLITES_KEY, {})[self._entry_id] = self

        async def handle_audio(msg: mqtt.ReceiveMessage) -> None:
            frame = parse_audio_frame(msg.payload)
            if frame is None:
                if self._warnings.allow("invalid_frame", monotonic()):
                    _LOGGER.warning("HomeTiles Assist audio frame ignored for %s: invalid frame",
                                    self._base)
                return
            session = self._session
            if session is not None:
                session.feed(frame)

        async def handle_status(msg: mqtt.ReceiveMessage) -> None:
            if not msg.payload:
                self._mic_withdrawn = True
                self._end_session()
            else:
                status = parse_status(msg.payload)
                if status is None:
                    if self._warnings.allow("invalid_status", monotonic()):
                        _LOGGER.warning("HomeTiles Assist status ignored for %s: invalid payload",
                                        self._base)
                    return
                self._mic_withdrawn = False
                if status["wake_words"] is not None:
                    self._available_wake_words = status["wake_words"]
                if status["active_wake_words"] is not None:
                    self._active_wake_words = [
                        word for word in status["active_wake_words"]
                        if word in self._available_wake_words]
                choice = wake_choice(status)
                if choice is not None:
                    self._chosen_wake_words, self._wake_listen = choice
                session = self._session
                if (session is not None and status["id"] == session.session_id
                        and status["state"] == "idle"):
                    # The panel ended capture on its own (max_ms, error).
                    if status["error"] and self._warnings.allow(
                            f"session_{status['error']}", monotonic()):
                        _LOGGER.warning("HomeTiles Assist capture on %s ended: %s",
                                        self._base, status["error"])
                    session.finish()
            self._refresh_available()
            self.async_write_ha_state()

        async def handle_wake(msg: mqtt.ReceiveMessage) -> None:
            event = parse_wake_event(msg.payload, self._available_wake_words)
            if event is None:
                if self._warnings.allow("invalid_wake", monotonic()):
                    _LOGGER.warning("HomeTiles Assist wake event ignored for %s: invalid or "
                                    "unknown wake word", self._base)
                return
            if self._run_active():
                _LOGGER.debug("HomeTiles Assist wake event %s on %s ignored: run active",
                              event.sequence, self._base)
                return
            if self._announcing:
                # The word may be heard in the announcement itself; a run
                # now would also take the answer of ask_question.
                _LOGGER.debug("HomeTiles Assist wake event %s on %s ignored: announcement "
                              "playing", event.sequence, self._base)
                return
            try:
                await self._async_start_run(wake_word_phrase(event.word))
            except HomeAssistantError as err:
                if self._warnings.allow("wake_start_failed", monotonic()):
                    _LOGGER.warning("HomeTiles Assist wake word on %s not started: %s",
                                    self._base, err.translation_key or err)

        async def handle_connected(msg: mqtt.ReceiveMessage) -> None:
            online = parse_connected(msg.payload)
            if online is None:
                return
            self._panel_online = online
            if not online:
                self._end_session()
                self._finish_tts()
                self._fail_play_waiters()
            else:
                # A panel keeps its timers in RAM: send them on every connect,
                # also one that restarted before its offline message arrived.
                self._schedule_timer_state()
            self._refresh_available()
            self.async_write_ha_state()

        async def handle_timer_request(msg: mqtt.ReceiveMessage) -> None:
            request = voice_timers.parse_request(msg.payload)
            if request is None:
                if self._warnings.allow("invalid_timer_request", monotonic()):
                    _LOGGER.warning("HomeTiles timer request ignored for %s: invalid payload",
                                    self._base)
                return
            await self._async_handle_timer_request(request)

        async def handle_speaker_status(msg: mqtt.ReceiveMessage) -> None:
            if not msg.payload:
                # The panel withdrew its speaker: nothing will finish.
                self._fail_play_waiters()
                return
            status = speaker.parse_status(msg.payload)
            if status is None:
                return
            self._speaker_streams = status["stream"]
            self._speaker_status_id = status["id"]
            self._speaker_playing = status["state"] != "idle"
            for request_id, waiter in self._play_waiters.items():
                waiter.update(request_id, status)
            if status["id"] in self._abandoned_plays and status["state"] != "idle":
                # A play the announcement already gave up on started late.
                self._abandoned_plays.remove(status["id"])
                self.hass.async_create_task(self._async_stop_speaker())
            if status["state"] != "idle":
                return
            if self._tts_request_id is not None and status["id"] == self._tts_request_id:
                if status["error"]:
                    _LOGGER.warning("HomeTiles Assist answer on %s could not be played: %s",
                                    self._base, status["error"])
                self._finish_tts()

        # Microphone frames are binary; encoding=None delivers them as bytes.
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, assist_audio_topic(self._base), handle_audio, qos=0, encoding=None))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, assist_status_topic(self._base), handle_status, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, assist_wake_topic(self._base), handle_wake, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, state_topic(self._base, "connected"), handle_connected, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, speaker.audio_status_topic(self._base), handle_speaker_status, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, voice_timers.assist_timer_topic(self._base), handle_timer_request, qos=0))
        self._register_timer_handler()

    async def async_will_remove_from_hass(self) -> None:
        satellites = self.hass.data.get(DOMAIN, {}).get(ASSIST_SATELLITES_KEY, {})
        if satellites.get(self._entry_id) is self:
            satellites.pop(self._entry_id, None)
        # Never leave the microphone running: the cancelled run sends stop.
        await self._async_cancel_run()
        self._cancel_tts_timer()
        self._tts_request_id = None
        self._fail_play_waiters()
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
        await super().async_will_remove_from_hass()

    # Configuration -------------------------------------------------------

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        available = []
        for word_id in self._available_wake_words:
            phrase, languages = wake_word_info(word_id)
            available.append(AssistSatelliteWakeWord(
                id=word_id, wake_word=phrase, trained_languages=languages))
        return AssistSatelliteConfiguration(
            available_wake_words=available,
            active_wake_words=list(self._active_wake_words),
            max_active_wake_words=MAX_ACTIVE_WAKE_WORDS)

    async def async_set_configuration(self, config: AssistSatelliteConfiguration) -> None:
        await self.async_set_active_wake_words(config.active_wake_words)

    async def async_set_active_wake_words(self, words: list[str]) -> None:
        """Home Assistant's own wake word setting: words listen, none stops."""
        active = [word for word in words
                  if word in self._available_wake_words][:MAX_ACTIVE_WAKE_WORDS]
        await self._async_send_wake_words(active)
        # The panel's retained status confirms it; until then show the request.
        self._active_wake_words = active
        if active:
            self._chosen_wake_words = active
        self._wake_listen = bool(active)
        self.async_write_ha_state()

    @property
    def wake_listen(self) -> bool:
        return self._wake_listen

    async def async_choose_wake_word(self, word: str) -> None:
        """The Wake word select: the panel listens for the chosen word.

        One switch for the microphone (user 2026-12-13): with the Listening
        switch gone, nothing else could turn listening back on, and a panel
        whose stored flag was off stayed deaf while the Microphone switch
        showed on (4B, 2026-12-14). Choosing a word therefore always listens.
        """
        if word not in self._available_wake_words:
            raise HomeAssistantError(f"Unknown wake word: {word}")
        await self._async_send_wake_words([word], True)
        self._chosen_wake_words = [word]
        self._active_wake_words = [word]
        self._wake_listen = True
        self.async_write_ha_state()

    async def _async_send_wake_words(self, words: list[str], listen: bool | None = None) -> None:
        try:
            sent = await self._async_send_assist(build_wake_words_command(words, listen))
        except Exception:  # noqa: BLE001 - reported as not connected below
            _LOGGER.debug("HomeTiles Assist wake words for %s failed", self._base,
                          exc_info=True)
            sent = False
        if not sent:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="assist_not_connected")

    async def async_set_microphone(self, enabled: bool) -> None:
        """Turn the panel's microphone privacy switch on or off.

        The panel accepts "on" only over the encrypted channel, so an
        unpaired panel can only be switched on at the panel itself.
        """
        if enabled and not self._paired:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="microphone_needs_pairing")
        try:
            sent = await self._async_send_assist(build_mic_command(enabled))
        except Exception:  # noqa: BLE001 - reported as not connected below
            _LOGGER.debug("HomeTiles microphone switch for %s failed", self._base,
                          exc_info=True)
            sent = False
        if not sent:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="assist_not_connected")
        if enabled:
            # Microphone on = the panel listens for its chosen word (one
            # switch, user 2026-12-13). An empty list with listen keeps the
            # panel's chosen word (build_wake_words_command).
            await self._async_send_wake_words([], True)
            self._wake_listen = True
            if self._chosen_wake_words:
                self._active_wake_words = list(self._chosen_wake_words)
            self.async_write_ha_state()

    # Timers (timer_host.py) ----------------------------------------------

    def _timer_connect_delay_s(self) -> float:
        return TIMER_CONNECT_DELAY_S

    def _timer_device(self) -> str | None:
        registry_entry = getattr(self, "registry_entry", None)
        return getattr(registry_entry, "device_id", None)

    async def _async_speak_timer_done(self, timer_id: str) -> None:
        finished = self._timers.finished(timer_id)
        if finished is None:
            return
        name, language = finished
        # Spoken through the satellite's announcements, where the Audio
        # page's Assist answers play.
        await self.async_internal_announce(
            message=voice_timers.done_phrase(name, language or self.hass.config.language),
            preannounce=False)

    # Announcements -------------------------------------------------------

    async def async_announce(self, announcement: AssistSatelliteAnnouncement) -> None:
        """Play the chime and the message; returns once they finished.

        They play where the Audio page's Assist answers play (sound_targets
        "assist"), and the lowering speakers go down meanwhile like for an
        answer. The panel's speaker works without its microphone, so only an
        offline panel refuses it.
        """
        if self._panel_online is False:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="announcement_unavailable")
        files = [(url, None) for url in (announcement.preannounce_media_id,) if url]
        if announcement.media_id:
            files.append((announcement.media_id, announcement))
        if not files:
            return
        targets = self._sound_targets()
        bridge = self._bridge()
        players = targets.with_role("assist") if bridge is not None else ()
        if not targets.panel_assist and not players:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="announcement_no_speaker")
        self._announcing += 1
        try:
            duck = getattr(bridge, "async_duck_speakers", None)
            if duck is not None:
                await duck("announce")
            for url, message in files:
                if targets.panel_assist:
                    self._play_on_players(players, url)
                    await self._async_play_and_wait(url)
                else:
                    await self._async_play_on_players_and_wait(players, url, message)
        finally:
            try:
                restore = getattr(bridge, "async_restore_speakers", None)
                if restore is not None:
                    await restore("announce")
            finally:
                # Wake words and tap to talk wait until the music is back.
                self._announcing -= 1

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        """Announce, then listen for the answer without a wake word.

        The run starts after Home Assistant set the satellite idle at the
        end of this call, so its listening state is not overwritten.
        """
        await self.async_announce(start_announcement)
        await self._async_start_run(None, eager=False)

    def _play_on_players(self, players, url: str) -> None:
        bridge = self._bridge()
        if bridge is None:
            return
        for target in players:
            self.hass.async_create_task(
                bridge.async_play_on_speaker(target.entity, url, speaker_level(target.volume)))

    async def _async_play_on_players_and_wait(self, players, url: str,
                                              announcement: AssistSatelliteAnnouncement | None) -> None:
        """Only media players play it: they report no end, so it ends after
        its own length (sound_targets.audio_seconds) and their start. Fails
        when none of them took it (unavailable, level 0, a failed call)."""
        self._drop_pending_answer()
        bridge = self._bridge()
        played = False
        for target in players:
            if await bridge.async_play_on_speaker(target.entity, url, speaker_level(target.volume)):
                played = True
        if not played:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="announcement_no_speaker")
        seconds = await self._async_file_seconds(url, announcement)
        await asyncio.sleep(seconds + ANSWER_START_S)

    async def _async_file_seconds(self, url: str,
                                  announcement: AssistSatelliteAnnouncement | None) -> float:
        """How long a file plays: Home Assistant's own TTS audio, else the
        file itself (read up to ANNOUNCE_LENGTH_MAX_BYTES), else a guess."""
        media_id = getattr(announcement, "original_media_id", None) if announcement else None
        try:
            if media_id and getattr(announcement, "media_id_source", None) == "tts":
                from homeassistant.components import tts  # noqa: PLC0415 - loaded with Assist

                extension, audio = await asyncio.wait_for(
                    tts.async_get_media_source_audio(self.hass, media_id), ANSWER_AUDIO_TIMEOUT_S)
            else:
                from homeassistant.helpers.aiohttp_client import (  # noqa: PLC0415
                    async_get_clientsession,
                )

                session = async_get_clientsession(self.hass)
                async with asyncio.timeout(ANNOUNCE_LENGTH_FETCH_TIMEOUT_S):
                    async with session.get(url) as response:
                        response.raise_for_status()
                        audio = await response.content.read(ANNOUNCE_LENGTH_MAX_BYTES + 1)
                if len(audio) > ANNOUNCE_LENGTH_MAX_BYTES:
                    raise ValueError("file too large to measure")
                extension = urlsplit(url).path.rsplit(".", 1)[-1] if "." in urlsplit(url).path else ""
            return await self.hass.async_add_executor_job(audio_seconds, extension, audio)
        except Exception as err:  # noqa: BLE001 - the guess still ends it
            _LOGGER.debug("HomeTiles announcement length for %s unknown: %s", self._base, err)
            return DEFAULT_ANSWER_SECONDS

    @callback
    def _drop_pending_answer(self) -> None:
        """A spoken answer that an announcement replaces reports no end;
        Home Assistant shows the announcement's state meanwhile."""
        if self._tts_request_id is None:
            return
        self._tts_request_id = None
        self._tts_started = False
        self._cancel_tts_timer()
        self._end_view()

    async def _async_stop_speaker(self) -> None:
        try:
            await speaker.async_publish_audio_command(
                self.hass, self._bridge(), self._paired, self._base,
                speaker.build_stop_command(), mqtt.async_publish)
        except Exception as err:  # noqa: BLE001 - nothing more to do
            _LOGGER.debug("HomeTiles announcement stop for %s failed: %s", self._base, err)

    def _abandon_play(self, request_id: str) -> None:
        """Stop a play the announcement gives up on: now when the panel
        plays it, else once it names it (stop has no id, so a newer clip that
        replaced it is never stopped)."""
        if self._speaker_status_id == request_id and self._speaker_playing:
            self.hass.async_create_task(self._async_stop_speaker())
            return
        self._abandoned_plays.append(request_id)
        del self._abandoned_plays[:-_MAX_ABANDONED_PLAYS]

    async def _async_play_and_wait(self, url: str) -> None:
        error = speaker.playable_url_error(url, https_allowed=True)
        if error is not None:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="announcement_not_played",
                                     translation_placeholders={"error": error})
        bridge = self._bridge()
        start_timeout = ANNOUNCE_START_TIMEOUT_S
        create_stream = getattr(bridge, "async_create_audio_stream", None)
        if self._speaker_streams and create_stream is not None:
            # Like an Assist answer: the Bridge decodes the file, so every
            # format Home Assistant plays works, not only mp3 and wav.
            try:
                url = await create_stream(url, speaker.AUDIO_RATE_SPEECH)
                start_timeout = ANNOUNCE_STREAM_START_TIMEOUT_S
            except ValueError as err:
                _LOGGER.debug("HomeTiles announcement for %s without the Bridge stream: %s",
                              self._base, err)
        request_id = speaker.new_request_id()
        loop = asyncio.get_running_loop()
        waiter = _PlayWaiter(loop.create_future(), loop.create_future())
        self._play_waiters[request_id] = waiter
        sent = False
        finished = False
        try:
            try:
                sent = await speaker.async_publish_audio_command(
                    self.hass, bridge, self._paired, self._base,
                    speaker.build_play_command(request_id, url), mqtt.async_publish)
            except Exception:  # noqa: BLE001 - reported as not sent below
                _LOGGER.debug("HomeTiles announcement for %s failed", self._base,
                              exc_info=True)
                sent = False
            if not sent:
                raise HomeAssistantError(translation_domain=DOMAIN,
                                         translation_key="announcement_not_sent")
            self._drop_pending_answer()
            # Either the panel names the file (or reports it failed) soon,
            # or the play was lost or replaced: fail instead of returning as
            # if it played, so start_conversation never listens after it.
            await asyncio.wait({waiter.started_future, waiter.future},
                               timeout=start_timeout, return_when=asyncio.FIRST_COMPLETED)
            if not waiter.future.done() and not waiter.started:
                self._announce_timed_out("start")
            try:
                error = await asyncio.wait_for(asyncio.shield(waiter.future),
                                               ANNOUNCE_FINISH_TIMEOUT_S)
            except TimeoutError:
                self._announce_timed_out("finish")
            finished = True
            if error is not None:
                raise HomeAssistantError(translation_domain=DOMAIN,
                                         translation_key="announcement_not_played",
                                         translation_placeholders={"error": error})
        finally:
            self._play_waiters.pop(request_id, None)
            if sent and not finished:
                # Timed out or cancelled: never leave it playing.
                self._abandon_play(request_id)

    def _announce_timed_out(self, stage: str) -> None:
        if self._warnings.allow(f"announce_timeout_{stage}", monotonic()):
            _LOGGER.warning("HomeTiles announcement on %s: the panel did not report it %s",
                            self._base, "starting" if stage == "start" else "finishing")
        raise HomeAssistantError(translation_domain=DOMAIN,
                                 translation_key="announcement_timeout")

    @callback
    def _fail_play_waiters(self) -> None:
        """The panel went offline (or the entity is removed): stop waiting."""
        for waiter in self._play_waiters.values():
            waiter.finish("offline")

    # Commands ------------------------------------------------------------

    async def _async_publish_stop(self, session_id: str) -> None:
        try:
            await self._async_send_assist(build_stop_command(session_id))
        except Exception as err:  # noqa: BLE001 - a lost stop is covered by max_ms
            _LOGGER.debug("HomeTiles Assist stop for %s failed: %s", self._base, err)

    @callback
    def _request_stop(self, session: AudioSession | None) -> None:
        """Ask the panel to stop capturing, at most once per session."""
        if session is None or session.stop_sent:
            return
        session.stop_sent = True
        session.finish()
        self.hass.async_create_task(self._async_publish_stop(session.session_id))

    @callback
    def _end_session(self) -> None:
        if self._session is not None:
            self._session.finish()

    async def _async_cancel_run(self) -> None:
        task = self._run_task
        self._run_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        # A run cancelled before its first step (started with eager=False)
        # never reached its own stop.
        session = self._session
        if session is not None and not session.stop_sent:
            session.stop_sent = True
            session.finish()
            self._session = None
            await self._async_publish_stop(session.session_id)

    def _run_active(self) -> bool:
        task = self._run_task
        return task is not None and not task.done()

    async def async_start_tap_to_talk(self) -> None:
        """Start one Assist run with the panel microphone."""
        if self._announcing:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="assist_announcing")
        await self._async_start_run(None)

    async def _async_start_run(self, phrase: str | None, eager: bool = True) -> None:
        """Start one Assist run; a wake word passes its phrase to the pipeline.

        eager=False starts the pipeline on the next loop pass (after the
        caller's own state changes).
        """
        if not self.available:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="assist_unavailable")
        # A new press replaces the running conversation; its stop goes out
        # before the new start.
        await self._async_cancel_run()
        self._finish_tts()
        session = AudioSession(new_session_id())
        self._session = session
        try:
            sent = await self._async_send_assist(build_start_command(session.session_id))
        except Exception:
            sent = False
            _LOGGER.debug("HomeTiles Assist start for %s failed", self._base, exc_info=True)
        if not sent:
            session.stop_sent = True
            session.finish()
            if self._session is session:
                self._session = None
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="assist_not_connected")
        self._run_task = self.hass.async_create_background_task(
            self._async_run(session, phrase), f"{DOMAIN}_assist_{self._entry_id}",
            eager_start=eager)

    async def _async_run(self, session: AudioSession, phrase: str | None = None) -> None:
        self._tts_started = False
        try:
            await self.async_accept_pipeline_from_satellite(
                session.stream(),
                start_stage=PipelineStage.STT,
                end_stage=PipelineStage.TTS,
                wake_word_phrase=phrase,
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - one failed run must not stick
            _LOGGER.warning("HomeTiles Assist run on %s failed: %s", self._base, err)
        finally:
            session.finish()
            if not session.stop_sent:
                session.stop_sent = True
                await self._async_publish_stop(session.session_id)
            if self._session is session:
                self._session = None

    # Pipeline ------------------------------------------------------------

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        event_type = event.type
        if event_type in _STOP_EVENTS:
            self._request_stop(self._session)
        if event_type is PipelineEventType.RUN_START:
            self._run_viewed = True
            self.hass.async_create_task(self._async_view_start(event.data))
        elif event_type is PipelineEventType.STT_END:
            self._send_view("heard", heard_text(event.data))
        elif event_type is PipelineEventType.INTENT_END:
            text = answer_text(event.data)
            if text:
                self._send_view("answer", text)
        if event_type is PipelineEventType.TTS_START:
            self._tts_started = True
        elif event_type is PipelineEventType.TTS_END:
            self._play_answer(event.data)
        elif event_type is PipelineEventType.RUN_END:
            if self._tts_started and self._tts_request_id is None:
                # TTS started but produced nothing playable.
                self._finish_tts()
            elif not self._tts_started and self._tts_request_id is None:
                # Nothing to say (nothing heard, an error): the card closes and
                # the music comes back now.
                self._end_view()
            self._tts_started = False

    # The panel's Assist card (assist_view.py) and the music around it ---

    def _send_view(self, state: str, text: str | None = None, pipeline: str | None = None) -> None:
        self.hass.async_create_task(self._async_send_assist(build_view_command(state, text, pipeline)))

    async def _async_view_start(self, data) -> None:
        """The run's start: the chosen assistant's name on the card, and the
        music on the Audio page's speakers lowered (sound_targets "duck")."""
        name = None
        try:
            from homeassistant.components.assist_pipeline import async_get_pipeline  # noqa: PLC0415

            pipeline = async_get_pipeline(self.hass, (data or {}).get("pipeline"))
            name = getattr(pipeline, "name", None)
        except Exception:  # noqa: BLE001 - the card shows without a name
            name = None
        await self._async_send_assist(build_view_command("run", pipeline=name))
        bridge = self._bridge()
        duck = getattr(bridge, "async_duck_speakers", None)
        if duck is not None:
            await duck()

    @callback
    def _end_view(self) -> None:
        """The run is over and its answer spoken: the card closes, the music
        goes back to its volume."""
        if not getattr(self, "_run_viewed", False):
            return
        self._run_viewed = False
        self._send_view("end")
        restore = getattr(self._bridge(), "async_restore_speakers", None)
        if restore is not None:
            self.hass.async_create_task(restore())

    @callback
    def _play_answer(self, data) -> None:
        tts_output = (data or {}).get("tts_output") or {}
        path = tts_output.get("url")
        if not path:
            return
        # Relative /api/tts_proxy URLs become absolute and signed, so the
        # panel can fetch them without a token of its own.
        url = async_process_play_media_url(self.hass, path)
        # The Audio page's Assist speakers say it (user 2026-12-12: one list
        # with a switch per speaker).
        targets = self._sound_targets()
        answering = targets.with_role("assist")
        bridge = self._bridge()
        if bridge is not None:
            for target in answering:
                self.hass.async_create_task(
                    bridge.async_play_on_speaker(target.entity, url, speaker_level(target.volume)))
        if not targets.panel_assist:
            # Only the media players: the answer ends after its own length.
            # Without any speaker nothing plays and RUN_END finishes it.
            if answering and bridge is not None:
                request_id = speaker.new_request_id()
                self._tts_request_id = request_id
                self._arm_tts_timer(request_id)
                self.hass.async_create_task(
                    self._async_finish_after_answer(request_id, tts_output.get("media_id")))
            return
        error = speaker.playable_url_error(url, https_allowed=True)
        if error is not None:
            if self._warnings.allow(f"tts_{error}", monotonic()):
                _LOGGER.warning("HomeTiles Assist answer for %s not sent: %s", self._base, error)
            return
        request_id = speaker.new_request_id()
        self._tts_request_id = request_id
        self._arm_tts_timer(request_id)
        self.hass.async_create_task(self._async_send_answer(request_id, url))

    async def _async_send_answer(self, request_id: str, url: str) -> None:
        bridge = self._bridge()
        try:
            create_stream = getattr(bridge, "async_create_audio_stream", None)
            if self._speaker_streams and create_stream is not None:
                try:
                    url = await create_stream(url, speaker.AUDIO_RATE_SPEECH)
                except ValueError as err:
                    # No camera listener: the panel downloads the answer itself.
                    _LOGGER.debug("HomeTiles Assist answer for %s without the Bridge stream: %s",
                                  self._base, err)
            sent = await speaker.async_publish_audio_command(
                self.hass, bridge, self._paired, self._base,
                speaker.build_play_command(request_id, url), mqtt.async_publish)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HomeTiles Assist answer for %s failed: %s", self._base, err)
            sent = False
        if not sent and self._tts_request_id == request_id:
            self._finish_tts()

    def _arm_tts_timer(self, request_id: str, delay_s: float = TTS_FINISH_TIMEOUT_S) -> None:
        self._cancel_tts_timer()

        def timed_out() -> None:
            self._tts_timer = None
            if self._tts_request_id == request_id:
                self._finish_tts()

        self._tts_timer = asyncio.get_running_loop().call_later(delay_s, timed_out)

    async def _async_finish_after_answer(self, request_id: str, media_id: str | None) -> None:
        """An answer only on media players: finished once its own length
        (sound_targets.audio_seconds) and the players' start have passed."""
        seconds = DEFAULT_ANSWER_SECONDS
        if media_id:
            try:
                from homeassistant.components import tts  # noqa: PLC0415 - loaded with Assist

                extension, audio = await asyncio.wait_for(
                    tts.async_get_media_source_audio(self.hass, media_id), ANSWER_AUDIO_TIMEOUT_S)
                seconds = await self.hass.async_add_executor_job(audio_seconds, extension, audio)
            except Exception as err:  # noqa: BLE001 - the guess still ends it
                _LOGGER.debug("HomeTiles Assist answer length for %s unknown: %s", self._base, err)
        if self._tts_request_id == request_id:
            self._arm_tts_timer(request_id, seconds + ANSWER_START_S)

    def _cancel_tts_timer(self) -> None:
        if self._tts_timer is not None:
            self._tts_timer.cancel()
            self._tts_timer = None

    @callback
    def _finish_tts(self) -> None:
        """The spoken answer ended (played, failed, timed out or replaced)."""
        had_answer = self._tts_request_id is not None or self._tts_started
        self._tts_request_id = None
        self._tts_started = False
        self._cancel_tts_timer()
        if had_answer and self.hass is not None:
            self.tts_response_finished()
            self._end_view()
