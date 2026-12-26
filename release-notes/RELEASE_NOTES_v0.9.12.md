# HomeTiles Bridge v0.9.12

Camera tiles can play live video, camera pictures are there sooner and sharper, the panels' new parts on free pins show up in Home Assistant, and the Bridge can use fixed ports and its own address.

## Changes

- **Live video on tiles.** A Camera tile set to **Live** gets the camera's own stream in the tile's size, up to 15 pictures per second, while it is on the panel's screen. The panel sets the pace. A camera without a stream sends its still picture every 3 seconds.
- **Camera.** FFmpeg starts with the panel's request, and the popup and the full screen come out of the same FFmpeg, so both open sooner. Pictures are compressed by their content: sharper when little moves, and small enough to stay smooth when much does. The new control starts with a camera's second opening after a restart of Home Assistant.
- **Parts on a panel's free pins.** Push buttons and rotary encoders become `event` entities, the humidity of a DHT sensor a `sensor`, LED strips a `light` with effects and a number for their speed. The panel's own temperature and humidity sensors have a history.
- **Address and ports.** The address of Home Assistant can be set for a panel, when adding it by IP and in its settings. The link and the camera stream can use fixed ports, set on the Bridge's own entry. This helps when Home Assistant runs in a container or the panel is in another network (#24).
- **Setup.** A panel that never connects is told apart from one that connected without pairing, with the address it was sent.

## Update Notes

Update through the Marketplace (Settings → Marketplace) and restart Home Assistant. Live video on tiles and the parts on free pins need HomeTiles v0.9.12 on the panel. The camera improvements also help older versions, but show fully with v0.9.12.

## Validation

1209 automated tests passed.

Thanks to @andredlng for the address and port settings and the clearer setup (#25, #26, #27), and to everyone testing.

**Full Changelog:** https://github.com/GalusPeres/HomeTiles-Bridge/compare/v0.9.11...v0.9.12
