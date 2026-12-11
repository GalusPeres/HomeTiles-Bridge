# HomeTiles Bridge v0.9.10

Notifications and voice timers on the panel, a screensaver that Home Assistant can switch, and media covers up to 12 MB.

## Changes

- **Voice timers.** "Set a timer for 10 minutes" works on a panel with speaker and microphone: the Bridge registers the panel for Home Assistant's timers, passes them to the panel on every connect, and carries out the panel's pause, resume, +1 min and cancel for its own timers. **Timer sound** selects one of five built-in chimes, off, or your own files in `<config>/hometiles/sounds`; **Timer volume** sets their level from 0 to 100 %, whatever the media volume is.
- **Messages.** A panel with the status card gets a notify entity, **Messages**. What you send with `notify.send_message` shows on the panel until somebody dismisses it there. `tab5_lvgl.send_message` adds an icon, a color and an ID of your own (the same ID replaces the earlier message), `tab5_lvgl.dismiss_message` takes one or all off the panel again, and the event `tab5_lvgl_message_dismissed` reports a message dismissed on the panel.
- **Home Assistant's notifications on the panel.** With the switch on the panel's Web Admin page **Notifications**, everything under the bell in Home Assistant's sidebar shows on the panel too; dismissing it on one side dismisses it on the other.
- **The panel's own rules.** Up to eight rules per panel, set on the same page: an entity, a condition (is, is not, above, below), a value, an optional waiting time, a text, an icon and color (or the entity's own icon), a sound and a view to open. The Bridge watches the entity; the message stays while the condition holds and disappears by itself afterwards. A rule fires again only after its condition was false in between. The entity field searches every Home Assistant entity when the panel has a Web Admin password, otherwise the released ones.
- **Screensaver from Home Assistant.** A **Screensaver** switch shows the panel's screensaver now; switched off, it ends the screensaver and shows Home. It also turns on when the screensaver starts by itself. The **View** select lists **Screensaver** under Home. **Screensaver After** and **Back to Home After** take the steps of **Display Standby After** (#176).
- **Device page.** **Display Standby** and **Display Brightness** moved from **Configuration** to **Controls**: Controls is what the panel does now, Configuration how it behaves. Their entity IDs stay the same.
- **Media covers up to 12 MB.** An internet radio sent covers of about 3 MB, which the former 1.5 MB limit dropped; every cover is still shrunk before it reaches the panel (#23).

## Update Notes

Update through the Marketplace (Settings → Marketplace; HACS before Home Assistant 2026.11) and restart Home Assistant. The new entities and the Notifications page need HomeTiles v0.9.10 on the display; the Bridge works with HomeTiles v0.9.9 as well.

## Validation

1113 automated tests passed, with new tests for each change.

Thanks to @derhally for the voice timers (#19), and to everyone reporting.

**Full Changelog:** https://github.com/GalusPeres/HomeTiles-Bridge/compare/v0.9.9...v0.9.10
