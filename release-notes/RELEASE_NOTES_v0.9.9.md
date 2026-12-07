# HomeTiles Bridge v0.9.9

Sensor tiles that no longer keep an old value, the rain radar also where RainViewer has none, and no deprecation warning in Home Assistant 2026.12.

## Changes

- **No more stale values.** The configuration the Bridge sends now and then carries every sensor's value. The Bridge read those values first and then waited for the Energy dashboard's sources, so a sensor that changed in that wait could get its older value back, and kept it on its tile until a restart. The values are now read right before the configuration is sent.
- **Live values for every panel.** With several panels paired, one Bridge entry sends each entity's state for all of them. An entry whose panel stopped using an entity kept that job and sent nothing any more, so the other panels kept an old value. The job now moves to an entry that still watches the entity.
- **Rain radar outside RainViewer's coverage.** Where RainViewer has no radar (for example in Russia, #21), it answers with empty pictures. Once a day per place the Bridge now reads RainViewer's coverage map and, without radar at home, takes the next source: the DWD in Germany, NASA's worldwide precipitation elsewhere. NASA's data is a few hours behind, so its picture shows its time.
- **Home Assistant 2026.12.** The Bridge registers each panel's device from plain values and no longer reads its details in a way Home Assistant 2026.12 warns about in the log.

## Update Notes

Update through the Marketplace (Settings → Marketplace; HACS before Home Assistant 2026.11) and restart Home Assistant. The Bridge works with HomeTiles v0.9.8 and v0.9.9 on the displays.

## Validation

1031 automated tests passed, with new tests for each of the four changes.

Thanks to everyone reporting.

**Full Changelog:** https://github.com/GalusPeres/HomeTiles-Bridge/compare/v0.9.8...v0.9.9
