"""The files media players fetch for a panel's sounds (sound_targets.py).

Two views under /api/tab5_lvgl: the built-in chimes as WAV
(chime_audio.py) and the user's own timer sounds from
<config>/hometiles/sounds (voice_timers.py). Both need Home Assistant's
authentication; the Bridge hands the players signed URLs
(async_process_play_media_url), as Home Assistant does for its own media.
"""

from __future__ import annotations

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, callback

from . import voice_timers
from .chime_audio import chime_wav
from .const import DOMAIN
from .sound_targets import API_ROOT, parse_chime_name

DATA_SOUND_VIEWS = "sound_views"


class HomeTilesChimeView(HomeAssistantView):
    """A built-in chime as a WAV file."""

    url = API_ROOT + "/chime/{name}"
    name = "api:tab5_lvgl:chime"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, name: str) -> web.Response:
        parsed = parse_chime_name(name)
        if parsed is None:
            return web.Response(status=404)
        data = await self._hass.async_add_executor_job(chime_wav, *parsed)
        return web.Response(body=data, content_type="audio/wav",
                            headers={"Cache-Control": "private, max-age=3600"})


class HomeTilesOwnSoundView(HomeAssistantView):
    """One of the user's own timer sounds."""

    url = API_ROOT + "/sound/{name}"
    name = "api:tab5_lvgl:sound"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        if not voice_timers.valid_sound_file_name(name):
            return web.Response(status=404)
        path = self._hass.config.path(*voice_timers.SOUNDS_DIR, name)
        if not await self._hass.async_add_executor_job(voice_timers.sound_file_usable, path):
            return web.Response(status=404)
        return web.FileResponse(path)


@callback
def async_register_sound_views(hass: HomeAssistant) -> None:
    """Once per Home Assistant start."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(DATA_SOUND_VIEWS) or getattr(hass, "http", None) is None:
        return
    data[DATA_SOUND_VIEWS] = True
    hass.http.register_view(HomeTilesChimeView(hass))
    hass.http.register_view(HomeTilesOwnSoundView(hass))
