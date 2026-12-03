# HomeTiles Bridge v0.9.9b3 (beta)

The rain radar shows rain also where RainViewer has no radar. Works with firmware v0.9.8.

## Changes

- **Rain radar outside RainViewer's coverage.** Where RainViewer has no radar (for example in Russia), it answers with empty pictures, so the Bridge kept them and the radar showed only the map. Once a day per place the Bridge now reads RainViewer's coverage map; without radar at home it takes the next source, the DWD in Germany and NASA's worldwide precipitation elsewhere. NASA's data is a few hours behind, so its picture shows its time. A coverage map that cannot be read changes nothing.
- From b2: a sensor tile no longer stops following its sensor when several panels are paired.
- From b1: the configuration's values are read right before it is sent, so they can never overwrite a newer value.

## Update Notes

Beta: install through HACS with "Show beta versions".

## Validation

Automated tests passed (1028), with new tests for a place without RainViewer radar, the daily coverage check and a coverage map that cannot be read. RainViewer's coverage was checked by hand for Moscow's area (no radar) and Munich (radar). Not yet checked in the maintainer's Home Assistant or on a panel.
