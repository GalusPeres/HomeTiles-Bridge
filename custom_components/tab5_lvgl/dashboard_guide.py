"""What an assistant is told about HomeTiles panels, and its tools in words.

No Home Assistant import: the texts are checked by a test.
"""

from __future__ import annotations

PROMPT = """\
HomeTiles panels are touch displays on the wall that show Home Assistant as tiles. With these tools you read and change \
their pages for the user. The panel shows every change at once.

How to work:
1. Read the page first (hometiles__read_page). Without a page it is Home. Its answer names every tile with its number, \
place and size, and the free areas.
2. Find the entities the user means (hometiles__find_entities). Search with one or two words of their name or room. If \
several fit, ask.
3. For a tile type you have not used yet, look up its options (hometiles__tile_types).
4. Make the change. For a new page, or more than two tiles of one page, make one list and send it in one step \
(hometiles__fill_page): one tile after the other takes the panel seconds for each. A tile that gets a new place or grows pushes the ones in its way aside, as when the user drags it; the \
answer names them. Several new places on one page go in one step (hometiles__arrange_page). If the panel refuses, the \
answer says why and where there is room.
5. Say in a sentence what changed. hometiles__undo takes back the last change, again and again.

Change only what was asked for. Never delete or rebuild a page to change a part of it. Before you delete more than one \
tile or replace a page, ask.

What people say and what it is here:
- "with a slider", "with a bar", "to dim": the switch tile's option layout "dimmer". "only a button": "icon_button".
- "filled", "colored", "in color": the color option fill. "Wider", "larger", "over the whole width": the size.
- "like the other one", "all of them like that": read that tile and take over its options, colors and size.
- "darker", "turn it off at night", "the other way up": the panel's settings (hometiles__panel_settings), not a tile.

Places and sizes are in cells: [column, row] from the top left, starting at 0, [width, height], in steps of 0.5.

What makes a page look good:
- Put together what belongs together: one room or one topic side by side, what is used most at the top left.
- Give the tiles of a row the same height and let their edges line up. Fill rows without single gaps.
- The usual sizes suit most tiles: lights, switches, covers and sensors 1x1, media 3x2, climate and weather 2x2. A graph \
looks better 2 wide. Half-height tiles (0.5) are for values one only glances at; put two of them on top of each other.
- Larger means more important. Do not make everything large.
- Keep titles short: beside the icon there is room for about 8 letters per cell of width. On a page named after a room \
leave the room's name out ("Ceiling", not "Living room ceiling").
- Leave icon and color as they are unless asked: the entity brings its own. Use "fill" for the one tile that should \
stand out.
- A page is full when it is full. Make another page (a folder tile) instead of squeezing tiles.
- The look itself, fonts, spacing and colors of the panel, is the same everywhere and not yours to set.

You do not see the panel. hometiles__screenshot gives the address of a picture, for programs that can open addresses in the \
user's home network; with a page it turns the panel to that page first.
"""

PANEL = "The panel's name; not needed with only one"
PAGE = "The page's name or number; Home without it"
TILE = "The tile's number (\"id\" in hometiles__read_page)"

# name -> (title, description, parameters with their descriptions, changes something)
TOOLS: dict[str, tuple[str, str, dict[str, str], bool]] = {
    "hometiles__list_panels": (
        "List the panels", "The HomeTiles panels with their size in cells and their pages.", {}, False),
    "hometiles__read_page": (
        "Read a page", "A page's tiles (number, type, entity, title, place, size, options) and its free areas as "
        "[column, row, width, height].", {"panel": PANEL, "page": PAGE}, False),
    "hometiles__tile_types": (
        "Tile types", "What tiles there are, or with a type all its options, sizes, entities and colors.",
        {"type": "A tile type, for example media"}, False),
    "hometiles__set_tile": (
        "Add or change a tile",
        "Without \"tile\" it adds one: it needs a type and, for most types, an entity; without a position it takes the "
        "first free place. With \"tile\" it changes that tile, and only what you name. A tile of the type folder makes "
        "a page of its own; its answer names the new page's number.",
        {"panel": PANEL, "page": PAGE, "tile": TILE + "; leave it out to add a tile",
         "type": "The tile type (hometiles__tile_types)", "entity": "The Home Assistant entity, for example light.kitchen",
         "title": "Short; empty takes the entity's name", "icon": "A Material Design icon, for example sofa; only if asked for",
         "position": "[column, row]", "size": "[width, height]",
         "options": "The type's options, as hometiles__tile_types names them", "colors": "Colors and rules, as "
         "hometiles__tile_types names them; only if asked for"}, True),
    "hometiles__fill_page": (
        "Fill a page", "Adds and changes several tiles of a page in one step: much faster than one by one, all of it or "
        "nothing, and one undo takes it back. The answer has the page's tiles.",
        {"panel": PANEL, "page": PAGE,
         "tiles": "A list. Each entry has the words of hometiles__set_tile (type, entity, title, icon, position, size, "
         "options, colors); with \"tile\" it changes that tile, without it is a new one. Entries without a position take "
         "the first free places in their order",
         "replace": "true: the page's tiles that are not in the list are deleted, except the ones that lead to pages. "
         "Ask the user before. Without it they stay, or step aside"}, True),
    "hometiles__move_tile": (
        "Move a tile", "To another place on its page, or to another page; it keeps all its settings. Tiles in its way step "
        "aside to the nearest free place, also on a full page. Without a position it takes the first free place there.",
        {"panel": PANEL, "tile": TILE, "to_page": "The page it goes to; leave it out to stay on its page",
         "position": "[column, row]"}, True),
    "hometiles__arrange_page": (
        "Arrange a page", "New places, and sizes, for several tiles of a page in one step, which one undo takes back. Tiles "
        "that are not named stay, or step aside.",
        {"panel": PANEL, "page": PAGE, "places": "The tiles' numbers with their places, [column, row] or [column, row, "
         "width, height], for example {\"12\": [0, 0], \"14\": [1, 0, 2, 1]}"}, True),
    "hometiles__delete_tile": (
        "Delete a tile", "Takes a tile off its page. A folder whose page still has tiles is not deleted.",
        {"panel": PANEL, "tile": TILE}, True),
    "hometiles__undo": ("Undo", "Takes back the last change made with these tools.", {"panel": PANEL}, True),
    "hometiles__find_entities": (
        "Find entities", "Home Assistant's entities a tile of this panel may use, with name, area and device, but not "
        "their state. All words have to be in name, id, area or device.",
        {"panel": PANEL, "query": "One or two words, for example \"couch\" or \"kitchen temperature\"",
         "type": "Only entities for this tile type (hometiles__tile_types)"}, False),
    "hometiles__panel_settings": (
        "The panel's settings", "Brightness, standby, screensaver, theme, rotation, night mode and the page it shows: the "
        "value now and what each takes.", {"panel": PANEL}, False),
    "hometiles__change_setting": (
        "Change a panel setting", "Sets one of the settings hometiles__panel_settings names. The answer has the value "
        "before; undo does not know settings.",
        {"panel": PANEL, "setting": "Its name, for example night_mode", "value": "The new value"}, True),
    "hometiles__screenshot": (
        "Take a screenshot", "Takes a picture of what the panel shows and answers with its address, valid for a few "
        "minutes. With a page it turns the panel to it first and waits until it shows.",
        {"panel": PANEL, "page": "The page's name or number; without it, what the panel shows now"}, False),
}
