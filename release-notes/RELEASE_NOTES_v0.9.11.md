# HomeTiles Bridge v0.9.11

The panel's sounds play on speakers in Home Assistant, the panel shows what Assist heard and answered, and timers work on panels without a microphone.

## Changes

- **Speakers of the Audio page.** A panel's sounds (notifications, timers, the wake word and the Assist answer) play on the media players chosen on its Web Admin page **Settings → Audio**, each with its own volume and switches. The Bridge sets the announcement level the way Sonos, Music Assistant and Squeezebox take it, plays half a second of silence before a chime, lowers the music while a sound plays, and keeps the speaker list across a restart of Home Assistant.
- **Assist card.** The Bridge passes Assist's progress to the panel, which shows a card while it listens, what it heard and the answer. The music on the Audio page's speakers gets quieter while Assist listens and answers, and a short sound follows the wake word.
- **One microphone switch.** The **Listening** switch is gone. **Microphone** on, or choosing a wake word, makes the panel listen.
- **Timers.** Panels without a microphone (ESP32-S3) get timers too. The timer's sound and volume are set on the panel's Audio page now; the **Timer sound** and **Timer volume** entities are gone.
- **Close Popup After.** A new select entity sets the time after which the panel closes an open popup without a touch.
- **Energy.** The Energy popup's year answers faster: closed months are kept, only the running month is read again.

## Update Notes

Update through the Marketplace (Settings → Marketplace) and restart Home Assistant. The new features need HomeTiles v0.9.11 on the display. Automations that use **Listening**, **Timer sound** or **Timer volume** need a change.

## Validation

1148 automated tests passed.

Thanks to everyone testing the betas and reporting.

**Full Changelog:** https://github.com/GalusPeres/HomeTiles-Bridge/compare/v0.9.10...v0.9.11
