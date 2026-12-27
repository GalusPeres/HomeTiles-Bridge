"""Room for a tile on a page that is taken: the tiles in its way step aside.

The rule is the Web Admin's when a tile is dragged there (HomeTiles
src/web/admin/tiles/placement.js, simulateGridReorderLayouts), so a page ends
up the same whoever moves the tile: a tile in the way takes the nearest free
place to its own, the first of them the nearest to where the moved tile was.

No Home Assistant import, so everything here is unit tested. Rectangles are
(column, row, width, height) in half cells.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

Rect = tuple[int, int, int, int]


def halves(place: Iterable[Any]) -> Rect:
    return tuple(round(float(part or 0) * 2) for part in place)  # type: ignore[return-value]


def cells(rect: Rect) -> list[float]:
    return [int(part / 2) if part % 2 == 0 else part / 2 for part in rect]


def overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _nearest(size: tuple[int, int], wish: tuple[int, int], width: int, height: int, step: int) -> list[Rect]:
    """Every place of this size, the nearest to `wish` first."""
    places = [(col, row, *size) for row in range(0, height - size[1] + 1, step) for col in range(0, width - size[0] + 1, step)]
    return sorted(places, key=lambda place: (abs(place[0] - wish[0]) + abs(place[1] - wish[1]), place[1], place[0]))


def _step_aside(places: Mapping[Any, Rect], fixed: Mapping[Any, Rect], order: list[Any], wish: tuple[int, int] | None,
                width: int, height: int, step: int) -> dict[Any, Rect] | None:
    now = {**places, **fixed}
    waiting = set(order)
    moved: dict[Any, Rect] = {}
    for number, name in enumerate(order):
        waiting.discard(name)
        old = places[name]
        blocked = [rect for other, rect in now.items() if other != name and other not in waiting]
        for place in _nearest(old[2:], wish if wish is not None and number == 0 else old[:2], width, height, step):
            if not any(overlap(place, rect) for rect in blocked):
                now[name] = moved[name] = place
                break
        else:
            return None
    return moved


def make_room(places: Mapping[Any, Rect], fixed: Mapping[Any, Rect], width: int, height: int) -> dict[Any, Rect] | None:
    """Where the tiles in the way of `fixed` go, or None when there is no room.

    places: the tiles on the page, in the order of their slots.
    fixed: the tiles that get a new place or are new, with it.
    """
    in_the_way = [name for name, rect in places.items() if name not in fixed and any(overlap(rect, new) for new in fixed.values())]
    if not in_the_way:
        return {}
    slots = {name: number for number, name in enumerate(places)}
    order = sorted(in_the_way, key=lambda name: (places[name][1], places[name][0], slots[name]))
    whole = all(part % 2 == 0 for rect in (*places.values(), *fixed.values()) for part in rect)
    # The first one takes the moved tile's old place, if one tile was moved.
    only = next(iter(fixed)) if len(fixed) == 1 else None
    wish = places[only][:2] if only in places else None
    step = 2 if whole else 1
    said = _step_aside(places, fixed, order, wish, width, height, step)
    if said is None:
        # The Web Admin gives up here. The large ones first often still fit.
        order.sort(key=lambda name: (-places[name][2] * places[name][3], places[name][1], places[name][0], slots[name]))
        said = _step_aside(places, fixed, order, None, width, height, step)
    return said
