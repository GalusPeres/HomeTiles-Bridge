# HomeTiles Bridge v0.9.10b9 (beta)

## Changes

- Screensaver from Home Assistant (#176): a new Screensaver switch shows the screensaver now and, switched off, ends it and shows Home. It also turns on when the screensaver starts by itself.
- The View select lists "Screensaver" right under Home.
- Two new selects under Configuration: "Screensaver After" and "Back to Home After", with the same steps as "Display Standby After" ("Never" switches either off). Changes on the panel show up in Home Assistant.
- "Display Standby" and "Display Brightness" move from Configuration to Controls: Controls is what the panel does now, Configuration how it behaves.
- Media covers up to 12 MB load (#23); larger covers from internet radios were dropped before. Every cover is still shrunk before it reaches the panel.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository. The Screensaver switch, both selects and the View entry need a panel firmware from test build b809 on; older panels do not get them.

## Validation

All Bridge tests passed. Not yet checked in the maintainer's Home Assistant.
