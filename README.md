# <img src="logo.png" width="34" alt="" align="top"> HomeTiles Bridge

[![Open your Home Assistant instance and open a repository in the Home Assistant Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=GalusPeres&repository=HomeTiles-Bridge&category=integration)

Home Assistant custom integration for the [HomeTiles](https://github.com/GalusPeres/HomeTiles) project. Bridges Home Assistant entities, sensors, weather, energy data and more to ESP32-based LVGL displays, over a direct link (HomeTiles v0.9.0 or newer) or MQTT.

## About

This integration is the Home Assistant companion for the **HomeTiles** firmware. It handles:

- Pushing entity states, metadata and icons to the display in real time
- Numeric sensor graphs plus bounded binary and textual-state timelines for 24 hours or 7 days
- Weather forecasts (daily, twice-daily day/night periods, and hourly)
- Energy dashboard data (consumption, solar, grid, battery, gas, water)
- Light, switch, cover, climate, media player, fan and scene/script/button control from the display
- Speaker, Assist and wake words for ESP32-P4 displays with audio hardware (early version), and voice timers with their own sound and volume
- Messages on the display: Home Assistant's notifications, a notify entity for automations, and the display's own rules
- The display's night mode from Home Assistant: dimmed or off between two times, its brightness, and how bright and how long after a touch
- The display's screensaver and standby from Home Assistant: a Screensaver switch, its start and Back to Home times, and a View select to open folders, popups and the screensaver
- Lock and alarm panel control from encrypted displays, with codes checked by Home Assistant or, for devices that ignore wrong codes, by the Bridge
- Experimental camera popups with local, receiver-paced JPEG video transport
- Auto-discovery of integration-owned sensors and device-announced local I/O

**Firmware repository:** [HomeTiles](https://github.com/GalusPeres/HomeTiles)

**Documentation:** [galusperes.github.io/HomeTiles](https://galusperes.github.io/HomeTiles/) — full setup guide, [bridge configuration](https://galusperes.github.io/HomeTiles/bridge/), tile reference, and FAQ

## Installation

### Via the Marketplace (Recommended)

Home Assistant 2026.11 replaced HACS with its own Marketplace; before that version, use HACS the same way.

1. Click the badge above (opens the repository in your Home Assistant), or add it by hand:
   - Settings > Marketplace > Add from link
   - GitHub link: `https://github.com/GalusPeres/HomeTiles-Bridge`
   - Click "Add"

2. Install the integration:
   - Open "HomeTiles Bridge" in the Marketplace
   - Click "Download"

3. Restart Home Assistant

4. Add the integration:
   - Settings > Devices & Services > Add Integration
   - Search for "HomeTiles Bridge"
   - A panel whose Pair button was pressed (Settings > System > Security) appears under Discovered. Where mDNS does not reach Home Assistant (Docker without host networking, VLANs), press Pair on the panel, then choose "Panel by IP address (direct connection)" and enter its IP address; "Manually over MQTT" is the form for MQTT panels.
   - Home Assistant in a container without host networking: the Bridge would send the panel the container's address, which the panel cannot reach. Enter the address the panel reaches Home Assistant at in the same form ("Address of Home Assistant for the panel"), and publish TCP ports 8140–8147 (and 8124–8131 for camera and audio) of the container. The address can be changed later in the panel's options under "Panel settings".
   - Fixed ports: the Bridge takes the first free port of 8140–8147 for the connection and of 8124–8131 for camera and audio. To name one port each in a firewall rule or a port mapping, open "Configure" on the "HomeTiles Bridge" entry and set them under "Network ports"; they apply after a restart of Home Assistant.

### Manual Installation

1. Copy the `custom_components/tab5_lvgl` directory to your Home Assistant `custom_components` folder
2. Restart Home Assistant
3. Add the integration via Settings > Devices & Services

## Configuration

Detailed instructions: [bridge documentation](https://galusperes.github.io/HomeTiles/bridge/)

Configure via the Home Assistant UI:

- **Panel Settings** - MQTT base topic, HA prefix, device metadata
- **Entity Configuration** - Sensors, binary sensors, weather, lights, switchable entities, covers, fans, locks, alarm panels, calendars, climate devices, media players, scenes/scripts/buttons
- **Energy Dashboard** - Electricity, gas and water from the HA Energy Dashboard
- **Security (encrypted commands)** - Optional. Encryption is set up on the display (Settings > System > Security > Encrypt). Home Assistant then shows a card under Discovered with a six-digit number; confirm it there and on the display if both show the same number. The Bridge then runs only encrypted, authenticated commands from that display and sends camera stream tokens encrypted; states and camera images stay unencrypted. A diagnostic sensor "Encryption" shows the state, and Configure > Security turns encryption off again. Without encryption, and with older firmware, everything works unencrypted as before. Protocol: [command-encryption.md](https://github.com/GalusPeres/HomeTiles/blob/main/docs-dev/command-encryption.md)

### Announcements and discovery

Any client on the MQTT broker can publish on the announcement topic, so the Bridge accepts an announcement only under the panel's own `tab5_lvgl/config/{id}/bridge` topic and, for an existing entry, only with that entry's base topic. A panel with encrypted commands signs its announcement; its entry then ignores unsigned or wrongly signed ones. New panels always get a discovery card (at most three waiting, five new panels per ten minutes), and linking a panel to an existing entry that has no panel yet also asks for confirmation. History requests run two at a time and 30 per minute per panel; extra requests wait in line. A numeric graph uses the Recorder statistics where it can and otherwise reads at most 60,480 state rows.

### Compatible Switch and Scene entities (v0.6.42)

Select the entity in **Entity Configuration**, then assign it to an existing tile in HomeTiles Web Admin. No extra tile type or popup is needed.

| Existing tile | Home Assistant domain | Action |
|---|---|---|
| Switch | `light`, `switch` | On/off; lights keep their supported brightness/color controls |
| Switch | `input_boolean` | Set a Toggle helper on/off |
| Switch | `automation` | Enable/disable triggers; turning off also stops running actions by HA default |
| Switch | `fan`, `humidifier`, `remote`, `siren` | On/off with the entity's configured defaults |
| Scene | `scene`, `script` | Activate the scene / start the script without additional fields |
| Scene | `button`, `input_button` | Press once |

Switch-compatible domains appear under **Switches / switchable entities**; lights retain their own selector. Actions appear under **Scenes / Scripts / Buttons**. Fan and Siren require both HA on/off feature flags; an unsupported entity is disabled. The existing on/off popup is used for non-light entities. Fan speed, humidity targets, remote commands/activities and siren tones are outside this tile's controls.

Automation on/off does not trigger its actions immediately. Use an HA script with defaults for actions that need parameters. Read-only `binary_sensor` and `event` entities cannot be switched or pressed. Vacuums, valves and update entities have different service semantics; Cover, Climate and Media keep their existing dedicated tiles, and locks, alarm panels and fans have their own (see below). See HA's [automation actions](https://www.home-assistant.io/docs/automation/services/), [button](https://www.home-assistant.io/integrations/button/), [input button](https://www.home-assistant.io/integrations/input_button/), [fan features](https://developers.home-assistant.io/docs/core/entity/fan/) and [siren features](https://developers.home-assistant.io/docs/core/entity/siren/).

Existing selections, aliases and topic names remain valid. The new firmware adds translated editor labels and propagates availability through all Switch tiles/popups. Ordinary `switch.*` on/off state payloads retain their legacy format; additional switch domains use the already supported `state`/`available` JSON shape. Unavailable or missing actions are ignored, while never-pressed buttons with an unknown timestamp remain usable. All switch/action commands must resolve to configured entities and use a fixed service allow-list. Retained commands are ignored after restart or reconnect.

Aliases remain stable when you reorder selections or add another domain with the same object name. Custom aliases still use `alias=entity_id` lines. Fresh setup and existing configurations use the same compatible selectors; no new configuration list is required.

### Locks, alarm panels and fans

Select them under **Fans**, **Locks** and **Alarm panels** in the entity configuration. The tiles read a retained JSON state on the additive `ha_prefix/<domain>/<object>/detail` topic; the plain `state` topic keeps its format for older firmware and other tiles.

Locks and alarm panels follow the rules of Home Assistant's own Google Assistant integration for secure devices:

- They can only be operated from a display that is encrypted (paired) and has a Web Admin password; the display confirms the password in every encrypted command. Their commands are accepted only encrypted; there is no plain `cmnd` topic for them.
- Home Assistant checks every code, exactly as when it is typed in the Home Assistant UI. Locking and arming need a code when the entity requires one; unlocking, opening and disarming always need the entity's code.
- Many devices ignore a wrong code without an error, so Home Assistant reports success and a display could show neither "wrong code" nor the lockout. For them, enter their codes under **Codes for locks and alarm panels** (comma separated, up to ten per device): the Bridge then checks every code from a display itself, answers a wrong one with `wrong_code` and counts it towards the lockout, and passes only a correct one on to Home Assistant. Leave the field empty for devices whose wrong codes Home Assistant reports. When the code on the device changes, change it there too.
- Alarmo reports a wrong code with an event (`alarmo_failed_to_arm`, reason `invalid_code`) instead of an error. The Bridge waits up to two seconds for Alarmo's verdict, so Alarmo panels show "wrong code" and the lockout without codes in the Bridge; Alarmo's other refusals, such as open sensors, are reported as a failed command. The wrong-code errors of Total Connect and Elmax are recognised as well.
- A lock or alarm panel without its own code, or with a default code, can only be unlocked, opened or disarmed without typing a code when it is listed under **Allow opening without a code**. Anyone at the display can then do so.
- The Bridge never logs or retains a code; it stores only the codes entered under **Codes for locks and alarm panels**, in its Home Assistant configuration. Per entity and display, one command with a code runs at a time and at most ten per minute. After five wrong codes, code entry is blocked for 30 seconds, doubling with every further wrong code up to one hour, and Home Assistant shows a notification. Only a correct code ends the block early.
- Arming modes follow the entity's supported features; triggering the alarm is not offered.

Fan tiles control on/off, speed, preset, oscillation and direction, each only when the entity supports it. Fans also remain selectable as switchable entities.

### Pages and tiles from Home Assistant

A panel on the direct connection with firmware v0.9.14 or newer can be set up from Home Assistant, by an assistant such as Claude or by actions in automations and scripts. The panel's Web Admin has to allow it once: **Settings > System > Security > Allow setup from Home Assistant**.

- **Assistants:** the Bridge offers the set of AI tools **HomeTiles** to Home Assistant's [Model Context Protocol](https://www.home-assistant.io/integrations/mcp_server/) integration (`/api/mcp/hometiles`): read a page, the tile types, find entities, add, change, move and delete a tile, arrange a page, undo, the panel's own settings such as brightness and night mode, and a screenshot. Tiles in the way of a new place step aside, as in the Web Admin. Only administrators can use it.
- **Actions:** `tab5_lvgl.get_dashboard`, `set_tile`, `move_tile`, `delete_tile`, `undo_dashboard_change`, `export_dashboard` and `import_dashboard`.
- **Screenshot:** a button and an image on the panel's device.

[How to connect Claude](https://galusperes.github.io/HomeTiles/home-assistant/#assistant)

### Calendars

Select them under **Calendars** in the entity configuration. A Calendar tile shows up to four of them. The Bridge reads their events with Home Assistant's `calendar.get_events` (the current month from a week before the 1st up to the two months after it) and publishes them retained on `ha_prefix/calendar/<object>/events`, in Home Assistant's local time: again when an event starts or ends, every 15 minutes (for edited future events and the new day), and on a snapshot. The list is bounded (96 events, 16 KB); when it has to drop events it drops the latest and shortens the window the panel shows, so a dropped day never looks free. Requires firmware with the Calendar tile; older firmware ignores the topic.

### Rain radar and webcams

A panel's Camera tile (HomeTiles v0.9.8 or newer) has a source in the Web Admin: Home Assistant, Rain radar or Webcam, with a list of entries under it. There is nothing to set up here: no option, no key, no extra integration.

The Bridge creates its own device "HomeTiles Bridge" without a form. It holds one camera entity per thing, never one per panel: `camera.ht_radar_home` for Home Assistant's home always exists and loads only when somebody looks at it while no panel uses it; every other place and every webcam exists while a panel uses it and goes with the last one. What a panel uses collects its pictures every 10 minutes, also while nobody looks. Home Assistant's camera window plays the radar as a loop with the time drawn in.

A place is Home Assistant's home, a zone, any town by name (Open-Meteo's geocoding, no key) or your own coordinates. A webcam is an https address of a public name: a picture, or a page whose `og:image` the Bridge reads, with no code per site. It fetches every 10 minutes; a site that refuses the Bridge (HTTP 401, 403, 429) is named in the panel's Web Admin, and the picture's own address works instead. Foto-Webcam and snow-online bring their last day from their archives at once; other webcams collect from when they are added. Check a site's terms: some ask for consent before their pictures are used.

Radar places and webcams keep their pictures alike, in `hometiles_cameras` in Home Assistant's configuration folder: at fixed times on the 10-minute grid (a webcam's own Last-Modified time where its site sends one, else when it came), one picture per slot, for 24 hours, and still there after a restart.

The sources are tried in order, so a failing one falls over by itself: RainViewer worldwide (free for personal use), then the DWD inside Germany, then NASA's worldwide precipitation layer, which runs several hours behind. If all of them fail, the last picture stays. Only the home location rounded to 0.1 degrees (about 10 km) leaves Home Assistant.

The Camera popup shows a time bar once there are two pictures: press Play or drag it by hand. The Bridge keeps the pictures and the panel asks for the one it shows, so the panel stores none. RainViewer brings its last two hours at once and the Bridge keeps collecting up to a day; a fallback source starts its own series with its newest picture.

The map is drawn from Natural Earth (public domain), the names use the Inter font (SIL Open Font License, `rain_radar_font.LICENSE.txt`). `tools/build_rain_radar_map.py` builds the data files.

### Voice access per display

Home Assistant decides with one exposure list which entities Assist may reach, for every voice device alike. The Bridge adds the LLM API **HomeTiles room control**, which gives each display its own lists instead:

1. **Configure → Voice access (this display)**: choose what the display's voice assistant may **control** and what it may only **read**, each by areas, labels and single entities. Nothing selected means no devices. Areas and labels leave out hidden, config and diagnostic entities; pick those one by one. Locks and alarm panels are only read.
2. Add a conversation agent with an LLM (Ollama, OpenAI, Anthropic, ...) and tick only **HomeTiles room control** under *Control Home Assistant*.
3. Make an Assist pipeline with that agent and **Prefer handling commands locally** switched off; Home Assistant's own command handling can reach every exposed entity.
4. Pick that pipeline in the display's **Assistant** select.

The API knows which display speaks and checks every request against that display's lists before it calls a fixed set of services (on/off, light brightness and color, cover position, thermostat, media, fan speed, timer helpers, scenes, scripts and buttons). Timers keep working on the display that started them, and a display sees and changes only its own timers; a timer cannot carry a command to run when it ends. A request that does not come from a display, such as typed chat, gets no devices.

## MQTT Topics

The integration and the display exchange these topics over MQTT, or, for a display on the direct link (HomeTiles v0.9.0 or newer), with the same topics over the display's own connection to the Bridge (TCP port 8140, or up to 8147 when it is taken):

| Topic | Direction | Description |
|---|---|---|
| `base_topic/stat/connected` | Display > HA | Connection status |
| `tab5_lvgl/config/{id}/bridge` | Display > HA | Device announcement and local I/O discovery |
| `tab5_lvgl/config/{id}/bridge/apply` | HA > Display | Full configuration push |
| `tab5_lvgl/config/{id}/bridge/icons` | HA > Display | Lightweight icon updates |
| `tab5_lvgl/config/{id}/history/*` | Bidirectional | Numeric, binary-sensor and textual sensor-state history request/response |
| `tab5_lvgl/config/{id}/weather/*` | Bidirectional | Weather forecast request/response |
| `tab5_lvgl/config/{id}/energy/*` | Bidirectional | Energy data request/response |
| `base_topic/cmnd/light` | Display > HA | Light control commands |
| `base_topic/cmnd/switch` | Display > HA | Compatible on/off control commands |
| `base_topic/cmnd/media` | Display > HA | Media player commands |
| `base_topic/cmnd/climate` | Display > HA | Climate temperature and HVAC mode commands |
| `base_topic/cmnd/cover` | Display > HA | Cover position, tilt, open, close and stop commands |
| `base_topic/cmnd/scene` | Display > HA | Scene/script activation or button press |
| `base_topic/cmnd/fan` | Display > HA | Fan on/off, speed, preset, oscillation and direction commands |
| `base_topic/stat/lock`, `base_topic/stat/alarm` | HA > Display | Result of an encrypted lock or alarm command (`ok`, `wrong_code`, `locked_out`, `busy`, ...; not retained) |
| `ha_prefix/<domain>/<object>/detail` | HA > Display | Retained lock, alarm panel and fan tile state |
| `ha_prefix/calendar/<object>/events` | HA > Display | Retained Calendar tile events |
| `base_topic/cmnd/camera` | Display > HA | Open or close an experimental camera stream |
| `base_topic/stat/camera` | HA > Display | Camera stream endpoint, protocol and status |
| `base_topic/secure/panel` | Display > HA | Encrypted commands, session requests and unpair once encrypted (replaces the `cmnd/*` topics above) |
| `base_topic/secure/bridge` | HA > Display | Encrypted session answers, camera replies, built-in camera requests and unpair once encrypted |
| `base_topic/stat/secure` | Display > HA | Retained encryption status (`active` and the public key id; empty when off) |
| `base_topic/pair/panel` | Display > HA | Encryption setup by number: start, nonce, confirm, abort (not retained) |
| `base_topic/pair/bridge` | HA > Display | Encryption setup by number: commit, nonce, confirm, abort (not retained) |
| `base_topic/cmnd/local_camera` | HA > Display | Request one still image from the display's own camera (not retained) |
| `base_topic/cmnd/local_camera` (`"action":"stream"`) | HA > Display | Start or keep alive the live stream (not retained): `{"v":1,"action":"stream","session":"<32 hex>","host":"<Bridge IPv4>","port":8124,"token":"<32 hex>","width":640,"height":360,"fps":15,"quality":65,"ttl_ms":6000}`, re-sent every 2 s while viewers exist |
| `base_topic/cmnd/local_camera` (`"action":"stream_stop"`) | HA > Display | Stop the live stream (not retained): `{"v":1,"action":"stream_stop","session":"<32 hex>"}` |
| `base_topic/stat/local_camera` | Display > HA | Retained built-in camera status (`ready`, `disabled`, `error`) |
| `base_topic/stat/local_camera/image/{id}` | Display > HA | Raw JPEG answer for request `{id}` (not retained) |
| `base_topic/stat/local_camera/error/{id}` | Display > HA | Error answer for request `{id}` (not retained) |
| `base_topic/cmnd/display_brightness` | HA > Display | Set normal display brightness (1-100%) |
| `base_topic/stat/display_brightness` | Display > HA | Current normal display brightness (1-100%) |
| `base_topic/cmnd/screensaver_brightness` | HA > Display | Set screensaver brightness (1-100%) |
| `base_topic/stat/screensaver_brightness` | Display > HA | Current screensaver brightness (1-100%) |
| `base_topic/cmnd/night_mode` | HA > Display | Change the night mode: a JSON object with any of `mode` (`normal`, `dim`, `off`), `start`, `end`, `brightness`, `touch_brightness`, `after` (seconds) |
| `base_topic/stat/night_mode` | Display > HA | The night mode's settings as one JSON object |
| `base_topic/cmnd/io/{channel_id}` | HA > Display | Local relay command (`ON`/`OFF`, not retained) |
| `base_topic/stat/io/{channel_id}` | Display > HA | Retained local relay or temperature state |

### Binary sensor protocol

The retained bridge configuration contains dedicated `binary_sensors` and
`binary_sensor_meta` arrays. Each available metadata entry includes its current
`state`, `available`, `device_class`, `last_changed`, name and icon. Live state
uses `<ha_prefix>/binary_sensor/<object_id>/state` with this JSON contract:

```json
{"state":"on","available":true,"device_class":"occupancy","last_changed":1788424370,"icon":"mdi:home"}
```

The live `icon` is resolved by Home Assistant for the current state. Default
device-class icons therefore follow state changes, while an icon explicitly set
in Home Assistant remains fixed; an icon selected directly on the HomeTiles tile
still has highest priority. If a configured entity no longer exists, the bridge
publishes a retained JSON-null tombstone so an old `on` or `off` value cannot
remain visible.

Legacy configurations that stored `binary_sensor.*` IDs in `sensors` are
migrated automatically. The numeric history request remains unchanged. Binary
history uses a separate versioned mode and accepts only configured entities:

```json
{"version":1,"kind":"binary","entity_id":"binary_sensor.desk_presence","hours":24,"max_transitions":48}
```

`hours` is limited to `24` or `168`; `max_transitions` defaults to 48 and must
be between 2 and 96. The response contains Unix-second `range_start`,
`range_end` and `last_changed` values, the current state and device class, plus
chronologically sorted `segments` (`start`, `end`, `state`) and `activity`
(`timestamp`, `state`). Both arrays remain within the requested limit. An
additive `2bit-hex` timeline (`timeline_points`, `timeline_encoding`, and
`timeline_data`) is built from paged Recorder state changes across the complete
requested period, so a busy 7-day sensor is not reduced to only its newest 96
changes. `timeline_complete` reports whether the bounded Recorder scan reached
the end of the period. `unknown` and `unavailable` are preserved.
`history_available: false` distinguishes a Recorder failure from a successful
query with no transitions.

Backward compatibility is part of the history contract. A request without a
`kind` discriminator always uses the established numeric response shape,
regardless of the entity's newly advertised `state_kind`. Binary responses keep
their bounded `segments` and `activity` arrays; the compact timeline is additive.
Likewise, `state_kind` only extends `sensor_meta` and does not replace its
existing entity ID, unit, name, value or icon fields. Older firmware may omit the
new request fields and ignore the new response and metadata fields safely.

### Textual sensor-state protocol

Each `sensor_meta` entry now adds `state_kind`, either `number` or `state`.
Home Assistant sensor metadata is authoritative: numerical state classes and
units remain on the established graph path, while enum, date, timestamp and
other nonnumeric sensor states use the same History and Activity layout as a
Binary Sensor. Older firmware safely ignores this additive metadata field.

The retained live state topic remains a plain payload for backwards
compatibility. Text is preserved exactly, including commas, underscores and
Unicode; decimal-comma normalization is applied only when the sensor is proven
numeric. History labels are limited to 32 UTF-8 bytes for the embedded payload;
longer values receive a stable hash suffix so different states are not silently
merged. The response's `current` value remains the trimmed HA state for display
and live-state comparison and is independently bounded to 255 UTF-8 bytes.
Textual history uses a separate request mode and accepts only a
configured `sensor.*` entity:

```json
{"version":1,"kind":"state","entity_id":"sensor.next_collection_waste","hours":168,"max_transitions":96}
```

The response provides the same bounded range, current-state, segment and
Activity fields as Binary Sensor history. Its 768-point timeline uses
`timeline_encoding: "palette4-hex"`: each hexadecimal digit indexes one of at
most 16 canonical, bounded state strings in `palette`. `unknown` and
`unavailable` occupy the first two entries. `palette_complete: false` explicitly
reports that more unique values existed than the embedded palette can represent;
timeline cells for omitted values deliberately use the safe `unknown` color.
The separate
`timeline_complete` independently reports whether the bounded Recorder scan
covered the full requested 24 hours or 7 days. Consecutive identical states are
collapsed, so attribute-only updates do not create false Activity rows.

Firmware may advertise local relays and temperature inputs in its device
announcement. IDs must be unique per panel and stay stable across firmware
updates. Omitting `local_io` keeps the last known configuration for compatibility
with older firmware; sending an empty list removes all local I/O entities.

```json
{
  "local_io": [
    {"id": "relay_1", "type": "relay", "name": "Desk Lamp", "entity_id": "switch.waveshare_touch_lcd_8_desk_lamp", "legacy_entity_ids": ["switch.waveshare_touch_lcd_8_relay_1"]},
    {"id": "temperature_1", "type": "temperature", "name": "Case Temperature", "entity_id": "sensor.waveshare_touch_lcd_8_case_temperature", "legacy_entity_ids": ["sensor.waveshare_touch_lcd_8_temperature_1"], "unit": "°C", "precision": 1}
  ]
}
```

`entity_id` is optional for backwards compatibility. When present, it must use
the `switch` domain for relays or the `sensor` domain for temperature inputs.
The internal `id` stays stable for MQTT topics and Home Assistant's `unique_id`,
while the visible `entity_id` may follow the channel name. The Bridge migrates
known automatically generated IDs and leaves user-renamed registry IDs intact.
Firmware may provide `legacy_entity_ids` for explicit old IDs. The Bridge
validates and deduplicates these IDs and requires the same entity domain. When
multiple identical panels use the same suggested ID, Home Assistant adds a
numeric suffix such as `_2`; migrations preserve that suffix deterministically.

## Requirements

- Home Assistant 2025.11 or newer
- An MQTT broker configured in Home Assistant only for displays on MQTT (firmware before v0.9.0, or a display not switched to the direct link)
- [HomeTiles](https://github.com/GalusPeres/HomeTiles) firmware

Binary sensors require a HomeTiles firmware build with the dedicated Binary
Sensor tile (type 20). Flash that compatible firmware before upgrading the bridge
to v0.6.39 or newer because older firmware does not understand the structured
binary-state payload.

Camera popups require HomeTiles firmware v0.6.3 or newer. Camera support is
experimental: the bridge transcodes the selected Home Assistant camera into
display-sized JPEG frames, so CPU usage depends on the source stream, resolution,
frame rate and number of simultaneously open panels.

A display with a built-in camera can additionally appear in Home Assistant as a
camera entity. The entity is created only when the firmware announces
`"local_camera": true` in its retained bridge configuration, which requires the
user to enable the camera on the display. Images are requested on demand as
single JPEG snapshots over MQTT; the bridge shares one request between all
viewers, caches the last frame for at least 1.5 seconds, never retains images
and refuses to stream a display's own camera back into that display's camera
popup.

When the firmware additionally announces `"local_camera_stream": true`, opening
the camera in Home Assistant shows a live MJPEG view. The first viewer sends a
`stream` request with a one-time session and token, the bridge repeats it every
2 seconds as a keepalive, and the last viewer stops the stream after a 3-second
grace period (the display also stops by itself after `ttl_ms` without a
keepalive). The display connects to the bridge's camera TCP port (8124-8131),
sends `HTCAMUP/1 <session> <token>\n` and uploads JPEG frames with the same
16-byte frame header, 8 KiB chunks and per-chunk acknowledgements as the camera
popup stream, so at most one chunk is ever unacknowledged. Frames are limited to
131072 bytes and must be complete JPEGs; the bridge keeps only the newest frame
per display. A viewer that receives no live frame for about 20 seconds, or whose
camera entity is removed or reloaded, is ended instead of showing a frozen
image. The full wire format is documented in
`custom_components/tab5_lvgl/local_camera_stream.py`.

## Release Process

- Run `python -m unittest discover -s tests -v`
- Run `python -m compileall -q custom_components/tab5_lvgl tests`
- Bump `custom_components/tab5_lvgl/manifest.json` version
- Commit and push to `main`
- Push the matching `v*` tag (for example `v0.6.32`); GitHub Actions creates
  the release
- Never create the GitHub release manually; wait for the tag workflow to finish
- Replace the generated release text with the matching checked-in release notes
  in `release-notes/`, for example
  `gh release edit v0.6.34 --notes-file release-notes/RELEASE_NOTES_v0.6.34.md`

## License

MIT License
