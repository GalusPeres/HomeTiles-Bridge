# HomeTiles Bridge v0.9.14

Claude, ChatGPT and your automations can build the panel's pages, a camera can stay a still picture in its popup and full screen, and Home Assistant no longer needs MQTT for a panel on the direct link.

## Changes

- **Set up panels from Home Assistant.** An AI app connected to Home Assistant can read, build and rearrange the pages, change the panel's settings, take a screenshot and undo its changes. The same is there as actions for automations. It works only for panels that allow it in their Web Admin, and only for administrators. See [how to set it up](https://galusperes.github.io/home-assistant/#assistant).
- **Camera as a still picture.** The popup and the full screen can show a picture every few seconds, each camera with its own interval (GalusPeres/HomeTiles#215). A still picture keeps to its interval now, whatever asks for it.
- **Camera video.** Pictures are held to their size from the first video after a restart on. The full screen of ESP32-S3 panels with 800x480 and 1024x600 gets larger ones (GalusPeres/HomeTiles#188).
- **Night mode** of a panel can be read and changed with entities of its own (GalusPeres/HomeTiles#75).
- **Time.** A panel that reaches no time server gets the time from Home Assistant (GalusPeres/HomeTiles#211).
- **Energy with Home Assistant 2027.1.** That version stores the Energy settings in a new form. Without this update the Energy tile and its list of sources stay empty there (#33).
- **Weather icons.** Services that send their own icon code, such as QWeather, get the icon of the weather condition (GalusPeres/HomeTiles#216).
- **Without MQTT** the Bridge starts again (#31). A panel that does use MQTT waits for a broker that starts late.
- **Home Assistant's warning** about the panel's device information is gone (#29).
- **Chinese,** simplified and traditional (#30).

## Update Notes

Update through the Marketplace (Settings → Marketplace) and restart Home Assistant. Update the panel to HomeTiles v0.9.14 as well: the setup from Home Assistant, the camera as a still picture and the time need both.

## Validation

1316 automated tests passed, 2 were skipped.

Thanks to @tracer99 for the fix for a missing MQTT (#32), to @Rustam751 for the Energy settings of Home Assistant 2027.1 (#33), and to @PraxiGEN for the Chinese texts (#30).

**Full Changelog:** https://github.com/GalusPeres/HomeTiles-Bridge/compare/v0.9.13...v0.9.14
