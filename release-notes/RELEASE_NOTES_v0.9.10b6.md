# HomeTiles Bridge v0.9.10b6 (beta)

## Changes

- The entity field of a notification rule in the panel's Web Admin searches every Home Assistant entity when the panel has a Web Admin password, like the tile fields do. It listed only the released sensors, lights, switches, climates and covers. Without a password it lists every released entity.
- The "other entity" field of a tile's icon colors searches through the Bridge as well: sensors, binary sensors, lights, switches, climates and covers.

## Update Notes

Beta: install through the Marketplace (HACS before Home Assistant 2026.11) with beta versions shown for this repository. Both fields need a panel firmware from test build b760 on; older firmware keeps working as before.

## Validation

All Bridge tests passed (1100). Not yet checked in the maintainer's Home Assistant.
