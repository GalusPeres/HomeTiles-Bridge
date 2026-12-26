"""A panel set up from Home Assistant: the tiles' words, places, moves, undo
and the questions over the direct link.

FakePanel keeps tiles like the firmware (slots, stable ids, no overlaps); the
form fields themselves were compared with the real firmware, every type with
every option (2026-12-27).
"""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs

from test_link_protocol import load_link_module

TILES = load_link_module("dashboard_tiles")
DASH = load_link_module("dashboard")
LINK = load_link_module("dashboard_link")
GUIDE = load_link_module("dashboard_guide")
BACKUP = load_link_module("dashboard_backup")
ROOT = Path(__file__).resolve().parents[1] / "custom_components/tab5_lvgl"


class FakePanel:
    def __init__(self, cols=6, rows=4, changes=True):
        self.cols, self.rows, self.changes = cols, rows, changes
        self.folders = {0: ("Home", 0)}
        self.pages = {0: {}}
        self.next_id = 1
        self.asked = []

    async def request(self, method, path, form=None):
        form = {key: str(value) for key, value in (form or {}).items()}
        self.asked.append((method, path, form))
        return getattr(self, (method + path).replace("/", "_"))(form)

    def GET_api_dashboard(self, _form):
        return {"success": True, "model": "Test", "firmware": "v1", "cols": self.cols, "rows": self.rows,
                "layout": "bar", "slots": 64, "changes": self.changes}

    def GET_api_folders(self, _form):
        return [{"id": key, "name": name, "parent_id": parent} for key, (name, parent) in self.folders.items()]

    def GET_api_tiles(self, form):
        page = self.pages[int(form["folder"])]
        if "index" in form:
            return page.get(int(form["index"]), {"type": 0, "view_id": 0})
        return [{**tile, "index": index} for index, tile in sorted(page.items())]

    def _overlaps(self, page, tile, index):
        def cells(one):
            return {(x, y) for x in range(round(one["col"] * 2), round((one["col"] + one["span_w"]) * 2))
                    for y in range(round(one["row"] * 2), round((one["row"] + one["span_h"]) * 2))}
        if tile["col"] + tile["span_w"] > self.cols or tile["row"] + tile["span_h"] > self.rows:
            return "Unsupported tile size"
        return next(("Tile overlaps" for key, other in self.pages[page].items()
                     if key != index and cells(other) & cells(tile)), None)

    def POST_api_tiles(self, form):
        page, index, number = int(form["folder"]), int(form["index"]), int(form["type"])
        before = self.pages[page].get(index)
        if number == 0:
            if before and before["type"] == 4 and self.pages[before["navigate_target"]]:
                return {"success": False, "error": "Folder not empty"}
            if before and before["type"] == 4:
                del self.pages[before["navigate_target"]], self.folders[before["navigate_target"]]
            self.pages[page].pop(index, None)
            return {"success": True}
        tile = {"type": number, "title": form.get("title", ""), "icon_name": form.get("icon_name", ""),
                "icon_colors": form.get("icon_colors", ""), "form": form,
                "sensor_entity": next((form[key] for key in form if key.endswith("_entity")), ""),
                "switch_style": form.get("switch_style", 0), "popup_open_mode": form.get("popup_open_mode", 1),
                "key_code": int(form.get("media_volume", 0)) + 2 * int(form.get("media_more", 0)),
                **{key: float(form[key]) for key in ("col", "row", "span_w", "span_h")}}
        if refused := self._overlaps(page, tile, index):
            return {"success": False, "error": refused}
        tile["view_id"] = before["view_id"] if before and before["type"] == number else self._new_id()
        if number == 4:
            tile["navigate_target"] = before["navigate_target"] if before else max(self.folders) + 1
            self.folders[tile["navigate_target"]] = (tile["title"], page)
            self.pages.setdefault(tile["navigate_target"], {})
        self.pages[page][index] = tile
        return {"success": True, "view_id": tile["view_id"]}

    def _new_id(self):
        self.next_id += 1
        return self.next_id

    def POST_api_tiles_move(self, form):
        page, index, to = int(form["folder"]), int(form["index"]), int(form["to"])
        tile = {**self.pages[page][index], "col": float(form["col"]), "row": float(form["row"])}
        slot = index if to == page else next(n for n in range(64) if n not in self.pages[to])
        if refused := self._overlaps(to, tile, slot if to == page else None):
            return {"success": False, "error": refused}
        del self.pages[page][index]
        self.pages[to][slot] = tile
        return {"success": True, "index": slot}


def run(coroutine):
    return asyncio.run(coroutine)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.panel = FakePanel()
        self.kept = []
        self.dash = DASH.PanelDashboard(self.panel.request, changed=self.kept.append)

    def add(self, **what):
        return run(self.dash.set_tile(**what))["tile"]

    def refused(self, coroutine, *words):
        with self.assertRaises(TILES.TileError) as caught:
            run(coroutine)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_a_page_with_tiles_that_find_their_place(self):
        page = run(self.dash.set_tile(type="folder", title="Living room", icon="mdi:sofa"))["tile"]["page"]
        first = self.add(page="living ROOM", type="switch", entity_id="light.ceiling", title="Ceiling")
        second = self.add(page=page, type="media", entity_id="media_player.sonos", options={"volume": True})
        self.assertEqual((first["position"], second["position"], second["size"]), ([0, 0], [1, 0], [3, 2]))
        self.assertEqual(second["options"], {"volume": True})
        said = run(self.dash.read_page("Living room"))
        self.assertEqual([tile["title"] for tile in said["tiles"]], ["Ceiling", ""])
        self.assertIn([4, 0, 2, 4], said["free"], "the free column on the right")
        self.assertEqual(run(self.dash.overview())["pages"],
                         [{"page": 0, "name": "Home"}, {"page": page, "name": "Living room", "inside": 0}])

    def test_an_edit_changes_only_what_it_names(self):
        made = self.add(type="switch", entity_id="light.a", title="A", icon="lamp", options={"layout": "dimmer"})
        self.add(tile=made["id"], title="B")
        form = self.panel.pages[0][0]["form"]
        self.assertEqual((form["title"], form["icon_name"], form["switch_entity"], form["switch_style"]),
                         ("B", "lamp", "light.a", "2"))
        self.assertEqual(self.panel.pages[0][0]["view_id"], made["id"], "the same tile")

    def test_places_are_checked_and_room_is_named(self):
        self.add(type="switch", entity_id="light.a", size=[2, 2])
        self.refused(self.dash.set_tile(type="switch", entity_id="light.b", position=[1, 1]),
                     "another tile is in the way", "[2, 0, 4, 4]")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.b", position=[5.5, 0]), "6 wide and 4 high")
        self.refused(self.dash.set_tile(type="media", entity_id="media_player.a", size=[4, 4]), "at most 3x3")
        self.refused(self.dash.set_tile(type="weather", entity_id="weather.a", size=[2, 0.5]), "at least 1 wide and 1 high")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.b", position=[0.3, 0]), "steps of 0.5")
        self.assertEqual(len(self.panel.pages[0]), 1, "nothing half made")

    def test_wrong_words_say_what_is_right(self):
        self.refused(self.dash.set_tile(type="lamp", entity_id="light.a"), "switch", "media")
        self.refused(self.dash.set_tile(type="climate", entity_id="light.a"), "climate")
        self.refused(self.dash.set_tile(type="climate"), "needs an entity")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.a", options={"layout": "round"}), "icon_button")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.a", options={"glow": 1}), "orientation")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.a", colors={"state_colors": []}), "icon_color")
        self.refused(self.dash.set_tile(type="switch", entity_id="light.a", page="Attic"), "there is no page", "Home (0)")
        self.refused(self.dash.set_tile(type="settings"), "no tile type")
        self.refused(self.dash.move_tile(77, to_page=0), "there is no tile 77")

    def test_the_entity_is_checked_first(self):
        asked = []

        async def check(entity, name):
            asked.append((entity, name))
            return f"{entity} is not in Home Assistant" if entity == "sensor.no" else None
        self.dash = DASH.PanelDashboard(self.panel.request, check_entity=check)
        self.refused(self.dash.set_tile(type="sensor", entity_id="sensor.no"), "is not in Home Assistant")
        self.add(type="weather", entity_id="weather.home", options={"temperature_sensor": "sensor.out"})
        self.assertEqual(asked[1:], [("weather.home", "weather"), ("sensor.out", "weather")])

    def test_a_move_keeps_the_tile(self):
        page = run(self.dash.set_tile(type="folder", title="Lights"))["tile"]["page"]
        lamp = self.add(type="switch", entity_id="light.a", title="Lamp")
        moved = run(self.dash.move_tile(lamp["id"], to_page="lights"))
        self.assertEqual((moved["page"], moved["tile"]["id"], moved["tile"]["position"]), (page, lamp["id"], [0, 0]))
        self.assertEqual(run(self.dash.move_tile(lamp["id"], position=[2, 1]))["tile"]["position"], [2, 1])
        self.refused(self.dash.move_tile(lamp["id"]), "say where to")
        run(self.dash.undo())
        back = run(self.dash.undo())
        self.assertEqual((back["page"], back["tile"]["position"]), (0, lamp["position"]))

    def test_undo_takes_back_step_by_step(self):
        lamp = self.add(type="switch", entity_id="light.a", title="Lamp")
        self.add(tile=lamp["id"], title="Other", size=[2, 1])
        run(self.dash.delete_tile(lamp["id"]))
        self.assertEqual(self.panel.pages[0], {})
        self.assertEqual(len(self.kept[-1]), 3)
        json.dumps(self.kept[-1])  # It can be stored.
        self.assertEqual(run(self.dash.undo())["tile"]["title"], "Other")
        # The tile is back with a new number; the older steps name the old one.
        self.refused(self.dash.undo(), "changed on the panel since")
        self.assertEqual(self.panel.pages[0][0]["title"], "Other", "it stays")

    def test_undo_leaves_what_someone_else_changed(self):
        self.add(type="switch", entity_id="light.a")
        self.panel.pages[0][0]["view_id"] = 99
        self.refused(self.dash.undo(), "changed on the panel since")
        self.refused(self.dash.undo(), "nothing to undo")

    def test_a_page_with_tiles_is_never_deleted_by_the_way(self):
        made = run(self.dash.set_tile(type="folder", title="Lights"))["tile"]
        self.add(page="Lights", type="switch", entity_id="light.a")
        self.refused(self.dash.delete_tile(made["id"]), "still has tiles")
        self.assertIn(made["page"], self.panel.pages)

    def test_the_panel_decides_whether_it_takes_changes(self):
        self.panel.changes = False
        for change in (self.dash.set_tile(type="switch", entity_id="light.a"), self.dash.move_tile(1, to_page=0),
                       self.dash.delete_tile(1), self.dash.undo()):
            self.refused(change, "Settings > System > Security")
        self.assertFalse([one for one in self.panel.asked if one[0] == "POST"])
        self.assertFalse(run(self.dash.overview())["changes_allowed"], "it can still be read")


class PlaceTests(unittest.TestCase):
    def test_free_places_on_whole_cells_first(self):
        page = [{"col": 0, "row": 0, "span_w": 1.5, "span_h": 1}, {"col": 0, "row": 1, "span_w": 6, "span_h": 1}]
        self.assertEqual(DASH.free_place(page, 6, 4, (1, 1)), (2, 0))
        self.assertEqual(DASH.free_place(page, 2, 2, (1, 1)), None)
        self.assertEqual(DASH.free_place([{"col": 0, "row": 0, "span_w": 1.5, "span_h": 1}], 3, 1, (1.5, 1)), (1.5, 0))
        self.assertEqual(DASH.free_place([{"col": 0, "row": 0, "span_w": 1, "span_h": 0.5}], 1, 1, (1, 0.5)), (0, 0.5))

    def test_hidden_tiles_take_no_room(self):
        self.assertEqual(DASH.free_place([{"col": 0, "row": 0, "span_w": 1, "span_h": 1, "layout_hidden": True}], 1, 1, (1, 1)), (0, 0))

    def test_a_half_row_below(self):
        """Upright panels have 4 x 6.5 cells."""
        full = [{"col": 0, "row": row, "span_w": 4, "span_h": 1} for row in range(6)]
        self.assertEqual(DASH.free_place(full, 4, 6.5, (1, 0.5)), (0, 6))
        self.assertEqual(DASH.free_place(full, 4, 6.5, (1, 1)), None)
        self.assertEqual(DASH.free_areas(full, 4, 6.5), [[0, 6, 4, 0.5]])

    def test_free_areas(self):
        self.assertEqual(DASH.free_areas([], 6, 4), [[0, 0, 6, 4]])
        self.assertEqual(DASH.free_areas([{"col": 0, "row": 0, "span_w": 6, "span_h": 4}], 6, 4), [])


class ColorTests(unittest.TestCase):
    def test_words_and_the_panels_record(self):
        record = TILES.write_colors("", {"icon_color": "#ff9800", "fill": True, "state_colors": [
            {"state": "on", "color": "#FFB300", "icon": "mdi:door-open", "fill": True},
            {"state": "tür auf", "contains": True, "color": "00ff00"}]})
        self.assertEqual(record, "v2\nFF9800\nfill 20\nis+ FFB300,door-open on\nhas 00FF00 tür auf")
        said = TILES.read_colors(record)
        self.assertEqual((said["icon_color"], said["fill"], len(said["state_colors"])), ("#FF9800", True, 2))
        self.assertEqual(TILES.write_colors(record, {"fill": False}), record.replace("fill 20\n", ""), "the rest stays")
        self.assertEqual(TILES.write_colors(record, {"state_colors": [], "fill": False, "icon_color": "automatic"}), "")

    def test_number_colors(self):
        bar = {"min": 0, "max": 50, "stops": [{"from": 25, "color": "#EF5350", "icon": "fire"}, {"from": 0, "color": "#42A5F5"}]}
        record = TILES.write_colors("", {"number_colors": bar})
        self.assertEqual(record, "v2\n\nbar smooth 0 50 0:42A5F5 500:EF5350,fire")
        self.assertEqual(TILES.read_colors(record)["number_colors"]["stops"][1], {"from": 25, "color": "#EF5350", "icon": "fire"})
        for wrong in ({"min": 5, "max": 5, "stops": bar["stops"]}, {"min": 0, "max": 50, "stops": bar["stops"][:1]},
                      {"min": 0, "max": 20, "stops": bar["stops"]}, {"stops": []}):
            with self.assertRaises(TILES.TileError):
                TILES.write_colors("", {"number_colors": wrong})


class CatalogueTests(unittest.TestCase):
    def test_every_type_is_explained(self):
        for name in TILES.catalogue():
            said = TILES.catalogue(name)
            self.assertTrue(said["about"].endswith("."), name)
            json.dumps(said)
            for key, option in said["options"].items():
                self.assertTrue(option["about"] and option["values"], f"{name}.{key}")
            # A new tile of the usual size passes its own rules.
            TILES.checked_size(name, TILES.KINDS[name].size)
        with self.assertRaises(TILES.TileError):
            TILES.catalogue("lamp")


class LinkTests(unittest.TestCase):
    def link(self, answer=None, **more):
        sent = []

        async def publish(text):
            sent.append(json.loads(text))
            if answer is not None:
                topic, payload = answer(sent[-1])
                asyncio.get_running_loop().call_soon(link.answered, topic, payload)
            return more.get("online", True)
        link = LINK.DashboardLink(publish, timeout_s=0.05)
        return link, sent

    def test_question_and_answer(self):
        link, sent = self.link(lambda asked: (f"b/stat/dashboard/{asked['id']}", b'200 application/json\n{"a":"\xc3\xa4"}'))
        answer = run(link.request("POST", "/api/tiles", {"title": "A & B=ä\n", "index": 3}))
        self.assertTrue(answer.ok)
        self.assertEqual(answer.json(), {"a": "ä"})
        self.assertEqual(parse_qs(sent[0]["q"]), {"title": ["A & B=ä\n"], "index": ["3"]})
        self.assertEqual((sent[0]["v"], sent[0]["m"], sent[0]["p"]), (1, "POST", "/api/tiles"))

    def test_a_picture_and_a_refusal(self):
        self.assertEqual(LINK.parse_answer(b"200 image/jpeg\n\xff\xd8\n\xff\xd9").body, b"\xff\xd8\n\xff\xd9")
        self.assertFalse(LINK.parse_answer(b'403 application/json\n{"error":"off"}').ok)
        for wrong in (b"", b"200\n{}", "200 a/b\nx", b"999 a/b\nx", b"x" * 200):
            self.assertIsNone(LINK.parse_answer(wrong))

    def test_no_answer(self):
        for made, code in ((self.link(), "timeout"), (self.link(online=False), "offline"),
                           (self.link(lambda asked: (f"b/stat/dashboard/{asked['id']}", b"??")), "invalid")):
            with self.assertRaises(LINK.DashboardLinkError) as caught:
                run(made[0].request("GET", "/api/folders"))
            self.assertEqual(caught.exception.code, code)

    def test_an_answer_nobody_waits_for(self):
        link, _ = self.link()
        self.assertFalse(link.answered("b/stat/dashboard/" + "0" * 16, b"200 a/b\n"))
        self.assertFalse(link.answered("b/stat/dashboard/../x", b"200 a/b\n"))
        with self.assertRaises(LINK.DashboardLinkError):
            LINK.build_request("0" * 16, "POST", "/api/tiles", {"title": "x" * 70_000})


class GuideTests(unittest.TestCase):
    """What an assistant reads names the tools and types there are."""

    def test_the_tools_and_their_words(self):
        source = (ROOT / "dashboard_llm.py").read_text(encoding="utf-8")
        calls = next(node.value for node in ast.parse(source).body if isinstance(node, ast.AnnAssign)
                     and getattr(node.target, "id", "") == "_CALLS")
        self.assertEqual([key.value for key in calls.keys], list(GUIDE.TOOLS))
        for name in re.findall(r"hometiles__[a-z_]+", GUIDE.PROMPT + json.dumps(GUIDE.TOOLS)):
            self.assertIn(name, GUIDE.TOOLS)
        for name, (title, description, parameters, changes) in GUIDE.TOOLS.items():
            self.assertTrue(title and description.endswith("."), name)
            self.assertIsInstance(changes, bool)
        # What the tool hands on is what the dashboard takes.
        taken = set(GUIDE.TOOLS["hometiles__set_tile"][2])
        self.assertEqual(taken, {"panel", "page", "tile", "type", "entity", "title", "icon", "position", "size", "options",
                                 "colors"})

    def test_the_actions_are_described(self):
        actions = next(node.value for node in ast.parse((ROOT / "dashboard_actions.py").read_text(encoding="utf-8")).body
                       if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "ACTIONS")
        services = (ROOT / "services.yaml").read_text(encoding="utf-8")
        for key, value in zip(actions.keys, actions.values):
            block = re.search(rf"^{key.value}:\n((?:  .*\n|\n)*)", services, re.M)
            self.assertIsNotNone(block, key.value)
            fields = set(re.findall(r"^    ([a-z_]+):$", block.group(1), re.M))
            named = {"panel"} | {one.args[0].value for one in value.elts[1].keys}
            self.assertEqual(fields, named, key.value)
        types = re.search(r"options: \[([a-z_, ]+)\]", services).group(1).split(", ")
        self.assertEqual(sorted(types), sorted(set(TILES.catalogue()) - {"animation"}))


class WiringTests(unittest.TestCase):
    def test_only_panels_that_can_answer(self):
        tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
        body = [node for node in tree.body if getattr(node, "name", None) == "dashboard_reachable"]
        capabilities = load_link_module("capabilities")
        scope = {"entry_transport": lambda entry: entry["transport"], "TRANSPORT_LINK": "link",
                 "supports": capabilities.supports, "merged_capabilities_data": lambda entry: entry}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[
            ast.alias(name="annotations")], level=0), *body], type_ignores=[])), "x", "exec"), scope)
        can = {"capabilities": capabilities.normalise_capabilities({"dashboard": True})}
        self.assertTrue(scope["dashboard_reachable"]({"transport": "link", **can}))
        self.assertFalse(scope["dashboard_reachable"]({"transport": None, **can}), "never over an MQTT broker")
        self.assertFalse(scope["dashboard_reachable"]({"transport": "link"}), "older firmware")


if __name__ == "__main__":
    unittest.main()
