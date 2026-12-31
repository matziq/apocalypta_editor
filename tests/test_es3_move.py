import json
import math
import unittest

from editor_model import EditorModel
from es3_document import inspect_document, serialize_document
from es3_move import MovePlanner, apply_moves
from es3_parser import parse
from test_es3_world import WRAPPER, game_object

FACING_X = {"x": 0, "y": math.sqrt(.5), "z": 0, "w": math.sqrt(.5)}


def loose(name, ref, position, *, kinematic=False, body_position=None):
    obj = game_object(name, ref, ref + "t")
    obj["components"][0].update(localPosition=dict(position), localRotation={"x": 0, "y": 0, "z": 0, "w": 1},
                                localScale={"x": 1, "y": 1, "z": 1})
    obj["components"].append({
        "__type": "UnityEngine.Rigidbody,UnityEngine.PhysicsModule", "_ES3Ref": ref + "rb", "goID": ref,
        "velocity": {"x": 0, "y": 0, "z": 0}, "isKinematic": kinematic,
        "position": dict(body_position or position), "rotation": {"x": 0, "y": 0, "z": 0, "w": 1},
    })
    return obj


def move_save(in_car=0, player_parent=None):
    player = game_object("Player", "player", "pt", player_parent)
    player["components"][0].update(localPosition={"x": 10, "y": 2, "z": 20}, localRotation=FACING_X)
    items = [
        loose("ammo_box_22(Clone)1", "a", {"x": 500, "y": 7, "z": -40}),
        loose("crate(Clone)2", "b", {"x": 600, "y": 1, "z": 1}),
        loose("locked(Clone)3", "k", {"x": 1, "y": 1, "z": 1}, kinematic=True),
        loose("drift(Clone)4", "d", {"x": 1, "y": 1, "z": 1}, body_position={"x": 5, "y": 1, "z": 1}),
        loose("shop(Clone)5", "s", {"x": 1, "y": 1, "z": 1}),
        loose("asleep(Clone)6", "i", {"x": 1, "y": 1, "z": 1}),
        game_object("held(Clone)7", "h", "ht", "pt"),
        game_object("inside(Clone)8", "n", "nt", "bt"),
    ]
    items[5]["active"] = False
    return json.dumps({
        "Player": {"__type": WRAPPER, "value": {"objs": {
            "Health": {"__type": "float", "value": 100}, "Player": player}}},
        "PlayerInCar": {"__type": "System.Object", "value": {"__type": "int", "value": in_car}},
        "shop(Clone)5": {"__type": WRAPPER, "value": {"objs": {"ForBuyInt": {"__type": "int", "value": 1}}}},
        "newGOArray_Items": {"__type": WRAPPER, "value": {"array": items}},
    })


class MoveNearPlayerTests(unittest.TestCase):
    def reasons(self, text):
        planner = MovePlanner(parse(text))
        return {obj.name: planner.reason(obj) for obj in planner.world.items}

    def test_only_unattached_loose_items_with_matching_physics_pose_can_move(self):
        reasons = self.reasons(move_save())
        self.assertIsNone(reasons["ammo_box_22(Clone)1"])
        self.assertIn("attached to or reference", reasons["crate(Clone)2"])
        self.assertIn("locked", reasons["locked(Clone)3"])
        self.assertIn("physics pose differs", reasons["drift(Clone)4"])
        self.assertIn("Shop", reasons["shop(Clone)5"])
        self.assertIn("Inactive", reasons["asleep(Clone)6"])
        self.assertIn("Only loose", reasons["held(Clone)7"])
        self.assertIn("Only loose", reasons["inside(Clone)8"])

    def test_unproven_player_state_blocks_every_move(self):
        for text, message in ((move_save(in_car=1), "on foot"),
                              (move_save().replace('"PlayerInCar"', '"Other"'), "on foot"),
                              (move_save(player_parent="bt"), "attached")):
            with self.subTest(message=message):
                self.assertIn(message, self.reasons(text)["ammo_box_22(Clone)1"])
                with self.assertRaisesRegex(ValueError, message):
                    apply_moves(text, {"a": (11.5, 2.5, 20)})

    def test_pocket_item_with_a_valid_loose_pose_cannot_move_or_be_deleted(self):
        data = json.loads(move_save())
        entry = "5|Item|0|9|0|0|0|0|0|0|1|1|500|7|-40|ammo_box_22%28Clone%291"
        data["Apocapocket.Slots"] = {"__type": "string", "value": json.dumps({"version": 3, "entries": [entry]})}
        text = json.dumps(data)
        model = EditorModel(text.encode())
        with self.assertRaisesRegex(ValueError, "Apocapocket quick slot 5"):
            model.stage_move(model.document.items[0])
        with self.assertRaisesRegex(ValueError, "Apocapocket quick slot 5"):
            apply_moves(text, {"a": (11.5, 2.5, 20)})
        self.assertEqual(model.stage_deletes(["a"], override=True)[0], 0)
        with self.assertRaisesRegex(ValueError, "Apocapocket quick slot 5"):
            serialize_document(text, {"delete:a": "override"})
        self.assertEqual(model.changes(), {})

        data["Player"]["value"]["objs"]["Player"]["components"][0]["parent"] = {"_ES3Ref": "other"}
        reasons = self.reasons(json.dumps(data))
        self.assertIn("Apocapocket quick slot 5", reasons["ammo_box_22(Clone)1"])
        self.assertIn("player is attached", reasons["crate(Clone)2"])

    def test_move_rewrites_only_transform_and_rigidbody_positions_in_front_of_player(self):
        text = move_save().replace('{"__type": "int", "value": 0}', '{"__type": "int"0}')
        planner = MovePlanner(parse(text))
        target = planner.target(0)
        self.assertEqual(target, (11.5, 2.5, 20.0))
        moved = apply_moves(text, {"a": target})
        old, new = (text.replace("500", "11.5").replace(': 7,', ': 2.5,').replace("-40", "20"), moved)
        self.assertEqual(old, new)
        second = planner.target(1)
        self.assertAlmostEqual(math.dist((second[0], second[2]), (10, 20)), 1.5, places=3)
        self.assertNotEqual(second, target)
        self.assertEqual(apply_moves(text, {}), text)

    def test_apply_refuses_ineligible_missing_or_distant_targets(self):
        text = move_save()
        for moves, message in (({"k": (11.5, 2.5, 20)}, "locked"), ({"zzz": (11.5, 2.5, 20)}, "no longer"),
                               ({"a": (90, 2.5, 20)}, "not near"), ({"a": (11.5, math.nan, 20)}, "Invalid")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                apply_moves(text, moves)

    def test_model_stages_moves_with_scalar_edits_and_saves_through_document(self):
        text = move_save()
        model = EditorModel(text.encode("utf-8"))
        item = next(i for i in model.document.items if i.object.name == "ammo_box_22(Clone)1")
        locked = next(i for i in model.document.items if i.object.name == "locked(Clone)3")
        with self.assertRaisesRegex(ValueError, "locked"):
            model.stage_move(locked)
        target = model.stage_move(item)
        self.assertEqual(model.stage_move(item), target)
        self.assertEqual(model.staged_move(item), target)
        with self.assertRaises(ValueError):
            model.stage("move:a", "1")
        model.stage("Player.Health", "50")
        changes = model.changes()
        self.assertEqual(changes, {"move:a": target, "Player.Health": 50})
        result = inspect_document(serialize_document(text, changes))
        moved = result.world.items[item.object.index]
        self.assertEqual(result.world.position(moved.transform), dict(zip("xyz", target)))
        self.assertEqual(next(f.value for f in result.fields if f.id == "Player.Health"), 50)

    def test_item_map_button_moves_item_and_saves_with_backup(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from native_gui import EditorGUI
        from test_native_gui import NativeGuiTests

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = move_save().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("Item Map")
                app.update()
                tree = NativeGuiTests.descendant(app.task_frame, "Treeview")
                button = NativeGuiTests.button(app, "Move near player")
                tree.selection_set("2")
                app.update()
                self.assertTrue(button.instate(["disabled"]))
                tree.selection_set("0")
                app.update()
                self.assertTrue(button.instate(["!disabled"]))
                button.invoke()
                app.update()
                self.assertEqual(app.model.changes(), {"move:a": (11.5, 2.5, 20.0)})
                self.assertEqual(path.read_bytes(), original)
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.assertTrue(app.save())
                saved = inspect_document(path.read_text("utf-8"))
                self.assertEqual(saved.world.position(saved.world.items[0].transform),
                                 {"x": 11.5, "y": 2.5, "z": 20})
                backups = list(root.glob("SaveGame1.es3.*.original.bak"))
                self.assertEqual([b.read_bytes() for b in backups], [original])
            finally:
                app.destroy()


if __name__ == "__main__":
    unittest.main()
