# HomeTiles Bridge v0.9.10b2 (beta)

Messages on the panel's new status card. They need a HomeTiles test build with the status card on the display; with v0.9.9 on the display nothing changes.

## Changes

- **Messages.** A panel whose firmware shows the status card gets a notify entity ("Messages"). What you send to it with `notify.send_message` shows as a row on the status card, with a bell and a count in the panel's head, until somebody dismisses it there.
- **`tab5_lvgl.send_message`:** the same with an icon, a color and an ID of your own. A message sent again with the same ID replaces the earlier one.
- **`tab5_lvgl.dismiss_message`:** takes one message off the panel again, or all of them without an ID.
- **Dismissed on the panel:** the event `tab5_lvgl_message_dismissed` carries the entity and the message ID, for automations that wait for it.
- The panel keeps up to eight messages, newest first. They stay over a reload of the integration; a Home Assistant restart empties the list.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository.

## Validation

1080 automated tests passed, 22 of them new for the messages. Not yet checked in the maintainer's Home Assistant.
