# HomeTiles Bridge v0.9.10b1 (beta)

Voice timers on the panel, built by @derhally. They need a HomeTiles test build with voice timers on the display; with v0.9.9 on the display nothing changes.

## Changes

- **Voice timers.** "Set a timer for 10 minutes" works on a panel with speaker and microphone: the Bridge registers the panel for Home Assistant's timers, passes its timers to the panel on every connect, and takes the panel's pause, resume, cancel and +1 min for its own timers only.
- **Timer sound:** a select with five built-in chimes, off, or your own files in `<config>/hometiles/sounds`.
- **Timer volume:** a number from 0 to 100 %; the chimes play at this level, unmuted, whatever the media volume is.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository.

## Validation

1058 automated tests passed, 27 of them new for the timers. The author used it with Home Assistant and a Waveshare 7B; not yet checked in the maintainer's Home Assistant.
