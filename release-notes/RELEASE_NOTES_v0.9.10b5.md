# HomeTiles Bridge v0.9.10b5 (beta)

## Changes

- Pause, resume, +1 min and cancel from the panel reach Home Assistant's timers again. Home Assistant renamed these calls of its timer manager and made them coroutines; the Bridge still used the former names, so each control ended with "'TimerManager' object has no attribute ..." in the log and did nothing. The Bridge now uses the current calls and falls back to the former ones on an older Home Assistant.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository.

## Validation

All Bridge tests passed (1100). Not yet checked in the maintainer's Home Assistant.
