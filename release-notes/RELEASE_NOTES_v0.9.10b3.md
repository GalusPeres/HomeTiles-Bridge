# HomeTiles Bridge v0.9.10b3 (beta)

More sources for the messages on the panel's status card. They need a HomeTiles test build with the Web Admin page "Notifications"; with v0.9.9 on the display nothing changes.

## Changes

- **Home Assistant's notifications on the panel.** With the switch on the panel's Web Admin page "Notifications", everything under the bell in Home Assistant's sidebar shows on the panel too. Dismissing one on the panel dismisses it in Home Assistant, and the other way round.
- **The panel's own rules.** Up to eight rules per panel, set on the same page: an entity, a condition (is, is not, above, below), a value, an optional waiting time and the text. The Bridge watches the entity; the message stays while the condition holds and disappears by itself afterwards. A rule does not fire again after a reconnect or after it was dismissed, only when the condition was false in between.
- A panel without a Web Admin password can only watch entities that are released to the panels.
- Messages carry where they come from, and a rule can ask for no sound.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository.

## Validation

1098 automated tests passed, 18 of them new for the sources. The part that talks to Home Assistant's notifications is not yet checked in the maintainer's Home Assistant.
