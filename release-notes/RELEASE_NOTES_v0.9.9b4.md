# HomeTiles Bridge v0.9.9b4 (beta)

No more deprecation warning from the Bridge in the log of Home Assistant 2026.12. Works with firmware v0.9.8.

## Changes

- **Home Assistant 2026.12.** At every start the Bridge read each panel's device details in a way Home Assistant 2026.12 warns about in the log and stops supporting in 2027.12. The Bridge now registers the device from plain values. Nothing changes for the panels or their entities.
- From b3: the rain radar shows rain also where RainViewer has no radar.
- From b2: an entry that no longer watches an entity hands its state publishes on to one that still does.
- From b1: the configuration's values are read right before it is sent, so they can never overwrite a newer value.

## Update Notes

Beta: install through HACS with "Show beta versions".

## Validation

Automated tests passed (1031), with new tests that run the entry setup against a DeviceInfo without dict access. Not yet checked in the maintainer's Home Assistant.
