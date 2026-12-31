import json
import re
import unittest
from unittest.mock import patch

from editor_model import EditorModel
from es3_delete import CLEANUP_DISABLED_REASON, DELETE_PREFIX, DeletePlanner, apply_deletes
from es3_document import inspect_document, serialize_document
from es3_parser import parse
from es3_world import WorldTransforms

WRAPPER = "ES3PlayMaker.PMDataWrapper,Assembly-CSharp-firstpass"


def obj(name, ref, transform, parent=None, active=True, prefab_refs=None, pos=(500, 0, 500)):
    data = {"__type": "GameObject", "_ES3Ref": ref, "transformID": transform, "name": name,
            "active": active, "components": [{
                "__type": "Transform", "_ES3Ref": transform, "goID": ref,
                "parent": {"_ES3Ref": parent} if parent else None,
                "localPosition": {"x": pos[0], "y": pos[1], "z": pos[2]}}]}
    if prefab_refs:
        data["es3Prefab"] = {"prefabId": "1000000000000000001", "refs": prefab_refs}
    return data


def save_text():
    player = obj("Player", "1111111111", "1111111112", pos=(0, 0, 0))
    corpse = obj("Rat_Dead(Clone)7", "2000000001", "2000000002")
    item = obj("bandage_1(Clone)8", "3000000001", "3000000002")
    named = obj("akms(Clone)9", "4000000001", "4000000002")
    holder = obj("box(Clone)10", "5000000001", "5000000002", prefab_refs={"1": "5000000009"})
    held = obj("ammo(Clone)11", "6000000001", "6000000002", parent="5000000009")
    hidden = obj("cigar(Clone)12", "7000000001", "7000000002", active=False)
    car = obj("PipeRat(Clone)13", "8000000001", "8000000002")
    return json.dumps({
        "Player": {"__type": WRAPPER, "value": {"objs": {"Player": player}}},
        "bandage_1(Clone)8": {"__type": WRAPPER, "value": {"objs": {
            "Quantity": {"__type": "int", "value": 3}, "owner": {"_ES3Ref": "3000000001"}}}},
        "Rat_Dead(Clone)7": {"__type": "System.Object", "value": 1},
        "ModLog": {"__type": "string", "value": "picked up akms(Clone)9"},
        "WildWasteland.LightSwitches.8000000001": {"__type": "bool", "value": True},
        "newGOArray_Items": {"__type": WRAPPER, "value": {"array": [
            corpse, item, named, holder, held, hidden]}},
        "newGOArray_Cars": {"__type": WRAPPER, "value": {"array": [car]}},
    }, indent=1)


class DeleteTests(unittest.TestCase):
    def setUp(self):
        enabled = patch("es3_delete.CLEANUP_WRITES_ENABLED", True)
        enabled.start()
        self.addCleanup(enabled.stop)

    def test_planner_allows_only_unreferenced_loose_objects(self):
        planner = DeletePlanner(save_text())
        reasons = {c.obj.name: c.reason for c in planner.candidates.values()}
        self.assertIsNone(reasons["Rat_Dead(Clone)7"])
        self.assertIsNone(reasons["bandage_1(Clone)8"])
        self.assertIn("leave ModLog naming a missing object", reasons["akms(Clone)9"])
        self.assertIn("1 attached part(s)", reasons["box(Clone)10"])
        self.assertIn("Attached to box(Clone)10", reasons["ammo(Clone)11"])
        self.assertIn("Inactive", reasons["cigar(Clone)12"])
        self.assertIn("vehicle", reasons["PipeRat(Clone)13"])
        self.assertEqual(planner.candidates["2000000001"].kind, "corpse")
        hard = {c.obj.name for c in planner.candidates.values() if c.hard}
        overridable = {c.obj.name for c in planner.candidates.values() if c.overridable}
        self.assertEqual(hard, {"akms(Clone)9"})
        self.assertEqual(overridable, {"box(Clone)10", "ammo(Clone)11", "cigar(Clone)12", "PipeRat(Clone)13"})
        part = planner.candidates["6000000001"]
        self.assertEqual(part.root_ref, "5000000001")
        self.assertEqual({m.name for m in part.group.members}, {"box(Clone)10", "ammo(Clone)11"})
        self.assertIn("WildWasteland.LightSwitches.8000000001", planner.candidates["8000000001"].group.keys)

    def test_owned_part_cancels_pending_group_and_blocks_every_deletion_path(self):
        data = json.loads(save_text())
        car = data["newGOArray_Cars"]["value"]["array"][0]
        part = obj("wheel(Clone)22", "8200000001", "8200000002", parent=car["transformID"])
        data["newGOArray_Items"]["value"]["array"].append(part)
        text = json.dumps(data)
        model = EditorModel(text.encode())
        self.assertEqual(model.stage_deletes(["8000000001", "2000000001"], override=True), (2, []))
        model.stage("item:3000000001:1:Quantity", "7")
        keys = model.ownership_keys(["8200000001"])
        self.assertEqual(model.set_owned(keys), 1)
        self.assertEqual(model.changes(), {"delete:2000000001": True, "item:3000000001:1:Quantity": 7})
        self.assertTrue(model.is_owned("8200000001"))
        self.assertFalse(model.is_owned("8000000001"))
        model.set_delete_radius(25)
        for ref in ("8000000001", "8200000001"):
            candidate = model.delete_planner.candidates[ref]
            self.assertIn(part["name"], candidate.hard)
            self.assertFalse(candidate.overridable)
            self.assertEqual(model.stage_deletes([ref], override=True)[0], 0)
            with self.assertRaisesRegex(ValueError, "Owned"):
                serialize_document(text, {"delete:" + ref: "override"}, owned=keys)
        saved = serialize_document(text, model.changes(), owned=keys)
        self.assertIn(car["name"], saved)
        self.assertIn(part["name"], saved)
        self.assertNotIn("Rat_Dead(Clone)7", saved)
        model.set_owned(model.ownership_keys(["8000000001"]))
        self.assertEqual(model.stage_deletes(["8200000001"], override=True)[0], 0)
        model.set_owned(frozenset())
        self.assertEqual(model.staged_deletes(), {"2000000001"})
        self.assertTrue(model.delete_planner.candidates["8200000001"].overridable)
        self.assertEqual(model.stage_deletes(["8200000001"], override=True)[0], 1)

    def test_owned_requires_exact_unique_instance_not_an_array_position_or_type(self):
        data = json.loads(save_text())
        data["Player"]["value"]["objs"]["Health"] = {"__type": "float", "value": 75}
        items = data["newGOArray_Items"]["value"]["array"]
        owned = EditorModel(save_text().encode()).ownership_keys(["3000000001"])
        items.reverse()
        items.append(obj("bandage_1(Clone)80", "3100000001", "3100000002"))
        model = EditorModel(json.dumps(data).encode(), owned=owned)
        self.assertTrue(model.is_owned("3000000001"))
        self.assertFalse(model.is_owned("3100000001"))
        self.assertEqual(model.stage_deletes(["3000000001", "3100000001"], override=True)[0], 1)
        self.assertEqual(model.staged_deletes(), {"3100000001"})
        other = frozenset({("3000000001", "bandage_1(Clone)80"), ("3100000001", "bandage_1(Clone)8")})
        model.set_owned(other)
        self.assertIsNone(model.deletion_lock("3000000001"))
        self.assertIsNone(model.deletion_lock("3100000001"))
        items[-1]["_ES3Ref"] = "3000000001"
        ambiguous = EditorModel(json.dumps(data).encode())
        with self.assertRaisesRegex(ValueError, "unique"):
            ambiguous.ownership_keys(["3000000001"])
        with self.assertRaisesRegex(ValueError, "unique"):
            ambiguous.ownership_keys(["missing"])

    def test_owned_prevents_deletion_not_moves_and_removal_does_not_unlock_inventory(self):
        from test_es3_move import move_save
        text = move_save()
        model = EditorModel(text.encode())
        keys = model.ownership_keys(["a", "h"])
        model.set_owned(keys)
        model.stage_move(model.document.items[0])
        result = serialize_document(text, model.changes(), owned=keys)
        moved = EditorModel(result.encode(), owned=keys)
        self.assertTrue(moved.is_owned("a"))
        self.assertEqual(moved.stage_deletes(["a", "h"], override=True)[0], 0)
        moved.set_owned(frozenset())
        self.assertIn("inventory", moved.delete_planner.reason("h"))
        self.assertEqual(moved.stage_deletes(["a", "h"], override=True)[0], 1)
        self.assertEqual(moved.staged_deletes(), {"a"})

    def test_override_deletes_whole_group_and_owned_mod_key_only(self):
        text = save_text()
        for ref in ("6000000001", "8000000001"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "attached|vehicle"):
                apply_deletes(text, [DeletePlanner(text).candidates[ref].root_ref])
        result = apply_deletes(text, ["5000000001", "8000000001"], overrides={"5000000001", "8000000001"})
        data = json.loads(result)
        names = [o["name"] for o in data["newGOArray_Items"]["value"]["array"]]
        self.assertEqual(names, ["Rat_Dead(Clone)7", "bandage_1(Clone)8", "akms(Clone)9", "cigar(Clone)12"])
        self.assertEqual(data["newGOArray_Cars"]["value"]["array"], [])
        self.assertNotIn("WildWasteland.LightSwitches.8000000001", data)
        original = json.loads(text)
        for key in ("Player", "ModLog", "bandage_1(Clone)8", "Rat_Dead(Clone)7"):
            self.assertEqual(data[key], original[key])
        with self.assertRaises(ValueError):
            apply_deletes(text, ["4000000001"], overrides={"4000000001"})
        with self.assertRaisesRegex(ValueError, "Inactive"):
            apply_deletes(text, ["7000000001"])
        with self.assertRaisesRegex(ValueError, "other edits"):
            apply_deletes(text, ["5000000001"], overrides={"5000000001"}, edited={"6000000001"})

    def test_player_car_and_hitched_trailer_are_flagged_but_user_decides(self):
        import base64
        import struct
        from es3_modstate import _CAR_FIELDS, decode_patrols
        from es3_vehicles import NO_RECORD, inspect_vehicles

        def string(value):
            raw = value.encode()
            return bytes([len(raw)]) + raw

        def car(name, entered):
            out = b""
            for key, kind in _CAR_FIELDS:
                out += {"s": lambda: string(name if key == "carName" else ""),
                        "f": lambda: struct.pack("<f", 0.0), "i": lambda: struct.pack("<i", 0),
                        "b": lambda: bytes([1 if key == "playerEntered" and entered else 0])}[kind]()
            return out

        cars = [("Motorcycle(Clone)20", True, ""), ("Driven(Clone)22", True, "Trailer_Big(Clone)21")]
        blob = (struct.pack("<ii", 1129271361, 14) + string("SaveGame2.es3") + struct.pack("<ii", 0, len(cars))
                + b"".join(car(n, e) for n, e, _ in cars) + struct.pack("<f", 0) + string("") + string("")
                + struct.pack("<ii", 844252247, len(cars)) + b"".join(string(tr) + b"\0" for *_, tr in cars))
        self.assertEqual([(c.name, c.player_entered, c.trailer) for c in decode_patrols(blob)], cars)
        data = json.loads(save_text())
        data["newGOArray_Cars"]["value"]["array"] += [
            obj("Motorcycle(Clone)20", "8100000001", "8100000002"),
            obj("Trailer_Big(Clone)21", "8200000001", "8200000002", prefab_refs={"1": "8200000009"}),
            obj("Driven(Clone)22", "8300000001", "8300000002")]
        data["newGOArray_Items"]["value"]["array"].append(
            obj("armorplate(Clone)23", "8400000001", "8400000002", parent="8200000009"))
        data["WildWasteland.Perks.Merchants.v1"] = {"__type": "string", "value": json.dumps({"lastCar": "Driven(Clone)22"})}
        data["Apocapatrol.Patrol"] = {"__type": "string", "value": base64.b64encode(blob).decode()}
        text = json.dumps(data, indent=1)
        planner = DeletePlanner(text)
        trailer, part = planner.candidates["8200000001"], planner.candidates["8400000001"]
        self.assertIsNone(trailer.hard)
        self.assertIn("Likely yours: Hitched to your car Driven(Clone)22", trailer.reason)
        self.assertIn("Attached to Trailer_Big(Clone)21", part.reason)
        driven = planner.candidates["8300000001"]
        self.assertIsNone(driven.hard)
        self.assertIn("lastCar", driven.reason)
        self.assertIn("You have sat in this vehicle", planner.candidates["8100000001"].reason)
        for ref in ("8200000001", "8300000001"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "yours"):
                apply_deletes(text, [ref])
        result = json.loads(apply_deletes(text, ["8200000001", "8300000001"],
                                          overrides={"8200000001", "8300000001"}))
        names = [o["name"] for o in result["newGOArray_Cars"]["value"]["array"]
                 + result["newGOArray_Items"]["value"]["array"]]
        self.assertFalse({"Trailer_Big(Clone)21", "armorplate(Clone)23", "Driven(Clone)22"} & set(names))
        self.assertEqual(result["WildWasteland.Perks.Merchants.v1"], data["WildWasteland.Perks.Merchants.v1"])
        tree = parse(text)
        vehicles = {v.name: v.warnings for v in inspect_vehicles(tree, WorldTransforms(tree), [])}
        self.assertIn(NO_RECORD, vehicles["Trailer_Big(Clone)21"])
        self.assertTrue(any(w.startswith("Likely yours: Hitched") for w in vehicles["Trailer_Big(Clone)21"]))
        data["Apocapatrol.Patrol"]["value"] = base64.b64encode(blob[:-3]).decode()
        broken = DeletePlanner(json.dumps(data, indent=1))
        self.assertIsNone(broken.candidates["8100000001"].hard)
        self.assertIn("could not be decoded", broken.candidates["8100000001"].reason)

    def test_model_override_is_explicit_and_rechecked_on_save(self):
        text = save_text()
        model = EditorModel(text.encode())
        self.assertEqual(model.stage_deletes(["6000000001"])[0], 0)
        marked, refused = model.stage_deletes(["6000000001", "4000000001"], override=True)
        self.assertEqual((marked, len(refused)), (1, 1))
        self.assertEqual(model.changes(), {DELETE_PREFIX + "5000000001": "override"})
        self.assertTrue(model.marked_for_deletion("6000000001"))
        result = serialize_document(text, model.changes())
        self.assertNotIn("box(Clone)10", result)
        self.assertNotIn("ammo(Clone)11", result)
        with self.assertRaisesRegex(ValueError, "attached"):
            serialize_document(text, {DELETE_PREFIX + "5000000001": True})
        model.unstage_deletes(["6000000001"])
        self.assertEqual(model.changes(), {})

    def test_marked_vehicle_and_cargo_are_skipped_by_bulk_edits(self):
        from bulk_actions import DEFAULT_TARGETS
        data = json.loads(save_text())
        data["Player"]["value"]["objs"]["Health"] = {"__type": "float", "value": 75}
        car = data["newGOArray_Cars"]["value"]["array"][0]
        data[car["name"]] = {"__type": WRAPPER, "value": {"objs": {
            "owner": {"_ES3Ref": car["_ES3Ref"]}, "Liquid": {"__type": "float", "value": 2},
            "LiquidCapacity": {"__type": "float", "value": 20}}}}
        bandage = data["newGOArray_Items"]["value"]["array"][1]
        bandage["components"][0]["parent"] = {"_ES3Ref": car["transformID"]}
        text = json.dumps(data)
        model = EditorModel(text.encode())
        self.assertEqual(model.stage_deletes([bandage["_ES3Ref"]], override=True), (1, []))
        model.maximize_items(DEFAULT_TARGETS)
        model.vehicle_action(None, "both", DEFAULT_TARGETS)
        self.assertEqual(model.changes(), {"delete:8000000001": "override", "Player.Health": 100})
        self.assertFalse(inspect_document(serialize_document(text, model.changes())).vehicles)

    def test_moves_and_deletions_are_mutually_exclusive(self):
        from test_es3_move import move_save
        model = EditorModel(move_save().encode())
        ammo = model.document.items[0]
        self.assertEqual(model.stage_deletes([ammo.object.ref]), (1, []))
        with self.assertRaisesRegex(ValueError, "Unmark"):
            model.stage_move(ammo)
        model.unstage_deletes([ammo.object.ref])
        model.stage_move(ammo)
        self.assertEqual(model.stage_deletes([ammo.object.ref])[0], 0)

    def test_delete_removes_entry_and_own_record_only(self):
        text = save_text()
        result = apply_deletes(text, ["2000000001", "3000000001"])
        data = json.loads(result)
        names = [o["name"] for o in data["newGOArray_Items"]["value"]["array"]]
        self.assertEqual(names, ["akms(Clone)9", "box(Clone)10", "ammo(Clone)11", "cigar(Clone)12"])
        self.assertNotIn("bandage_1(Clone)8", data)
        self.assertNotIn("Rat_Dead(Clone)7", data)
        original = json.loads(text)
        for key in ("Player", "ModLog", "WildWasteland.LightSwitches.8000000001", "newGOArray_Cars"):
            self.assertEqual(data[key], original[key])
        tree = parse(result)
        for key in ("Player", "ModLog", "newGOArray_Cars"):
            node, old = tree.props[key], parse(text).props[key]
            self.assertEqual(result[node.start:node.end], text[old.start:old.end])
        self.assertEqual(apply_deletes(text, []), text)

    def test_delete_save_parses_result_once_and_matches_fresh_inspection(self):
        import es3_delete
        import es3_document
        text = save_text()
        expected = apply_deletes(text, ["2000000001"])
        parsed = []

        def counting(source):
            parsed.append(source)
            return parse(source)

        with patch.object(es3_delete, "parse", counting), patch.object(es3_document, "parse", counting):
            result, document = es3_document.serialize_checked(text, {DELETE_PREFIX + "2000000001": True})
        self.assertEqual(result, expected)
        self.assertEqual(parsed.count(result), 1)
        fresh = inspect_document(result)
        for name in ("fields", "readonly", "items", "vehicles", "tree", "text"):
            self.assertEqual(getattr(document, name), getattr(fresh, name), name)

    def test_reduced_haystack_counts_like_the_full_text(self):
        text = ('{"a(Clone)1":"x a(Clone)1a(Clone)1 a(Clone)12","b":"a(Clone)1","c":1}"a(Clone)1"2'
                '"p%28Clone%291","q":"p%28Clone%291p%28Clone%291" + "r\\\\u0028s"a(Clone)1')
        planner = DeletePlanner.__new__(DeletePlanner)
        planner.text, planner._runs, planner._haystacks = text, None, {}
        for needle in ("a(Clone)1", "a(Clone)12", "p%28Clone%291", "+ ", "\\\\u0028", 'a(Clone)1"', "x", ""):
            with self.subTest(needle=needle):
                hay = planner._haystack(needle)
                self.assertEqual(hay.count(needle), text.count(needle))
                pattern = re.compile(re.escape(needle) + r"(?!\d)")
                self.assertEqual(len(pattern.findall(hay)), len(pattern.findall(text)))
        self.assertLess(len(planner._haystack("a(Clone)1")), len(text))

    def test_apocapocket_url_encoded_slot_reference_protects_item(self):
        # Regression: v2.0.14 deleted quick-slot weapons because Apocapocket stores "%28Clone%29".
        data = json.loads(save_text())
        data["Apocapocket.Slots"] = {"__type": "string", "value": json.dumps({"version": 3, "entries": [
            "4|Weapon|0|9|0|0|0|0|0|0|1|1|424.0|-10.5|489.7|bandage_1%28Clone%298"]})}
        planner = DeletePlanner(json.dumps(data, indent=1))
        self.assertIn("Apocapocket quick slot", planner.reason("3000000001"))
        self.assertIsNone(planner.reason("2000000001"))

    def test_cleanup_history_and_magazine_ledger_are_protected_not_live_references(self):
        data = json.loads(save_text())
        car = data["newGOArray_Cars"]["value"]["array"][0]
        part = obj("crossbow(Clone)14", "8100000001", "8100000002", parent=car["transformID"])
        data["newGOArray_Items"]["value"]["array"].append(part)
        history = "WildWasteland.CleanupProtected"
        ledger = "Apocaunloader.Magazines"
        data[history] = {"__type": "System.String[],mscorlib",
                         "value": ["older(Clone)1", part["name"], "bandage_1(Clone)8"]}
        encoded = "crossbow%28Clone%2914"
        data[ledger] = {"__type": "string", "value": f"{ledger}|1\nC|crossbow\nM|{encoded}|crossbow|12|0"}
        text = json.dumps(data, indent=1)
        planner = DeletePlanner(text)
        self.assertTrue(planner.candidates["3000000001"].overridable)
        self.assertTrue(planner.candidates["8100000001"].overridable)
        self.assertIn("Wild Wasteland", planner.reason("8000000001"))
        self.assertIn("crossbow(Clone)14", planner.reason("8000000001"))
        with self.assertRaisesRegex(ValueError, "Wild Wasteland"):
            apply_deletes(text, ["3000000001"])
        result = apply_deletes(text, ["8000000001"], overrides={"8000000001"})
        before, after = parse(text), parse(result)
        for key in (history, ledger):
            a, b = before.props[key], after.props[key]
            self.assertEqual(text[a.start:a.end], result[b.start:b.end])
        self.assertEqual(WorldTransforms(after).cars, [])
        self.assertNotIn(part["name"], [item.name for item in WorldTransforms(after).items])
        self.assertIn("bandage_1(Clone)8", [item.name for item in WorldTransforms(after).items])

        for key, record in (
            ("Apocapocket.Slots", {"__type": "string", "value": f"3|Weapon|{encoded}"}),
            ("UnknownMod", {"__type": "string", "value": part["name"]}),
            (history, {"__type": "unknown", "value": [part["name"]]}),
            (history, {"__type": "System.String[],mscorlib", "value": ["owner=" + part["name"]]}),
            (ledger, {"__type": "string", "value": data[ledger]["value"].replace("|1\n", "|2\n")}),
            (ledger, {"__type": "string", "value": f"{ledger}|1\nM|{encoded}|crossbow|12|0"}),
            (ledger, {"__type": "string", "value": data[ledger]["value"] + "\nM|bad%ZZ|crossbow|1|0"}),
        ):
            with self.subTest(key=key, record=record):
                unsafe = json.dumps({**data, key: record})
                self.assertIsNotNone(DeletePlanner(unsafe).candidates["8000000001"].hard)
                with self.assertRaises(ValueError):
                    apply_deletes(unsafe, ["8000000001"], overrides={"8000000001"})

    def test_delete_every_array_member_and_refusals_write_nothing(self):
        text = save_text()
        cars_only = apply_deletes(text, ["2000000001", "3000000001"])
        self.assertEqual(len(WorldTransforms(parse(cars_only)).items), 4)
        for ref in ("4000000001", "6000000001", "8000000001", "999"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                apply_deletes(text, [ref])

    def test_model_stages_deletes_and_rejects_conflicting_edits(self):
        text = save_text()
        model = EditorModel(text.encode())
        marked, refused = model.stage_deletes(["2000000001", "4000000001"])
        self.assertEqual((marked, len(refused)), (1, 1))
        changes = model.changes()
        self.assertEqual(changes, {DELETE_PREFIX + "2000000001": True})
        result = serialize_document(text, changes)
        self.assertNotIn("Rat_Dead(Clone)7", result)
        model.unstage_deletes(["2000000001"])
        self.assertEqual(model.changes(), {})
        with self.assertRaises(ValueError):
            serialize_document(text, {DELETE_PREFIX + "3000000001": True,
                                      "item:3000000001:1:Quantity": "5"})


class PlayerRadiusTests(unittest.TestCase):
    def planner_with(self, corpse_pos, player_pos=(0, 0, 0), radius=100):
        data = json.loads(save_text())
        player = data["Player"]["value"]["objs"]["Player"]["components"][0]["localPosition"]
        corpse = data["newGOArray_Items"]["value"]["array"][0]["components"][0]["localPosition"]
        if player_pos is None:
            del data["Player"]
        else:
            player.update(zip("xyz", player_pos))
        corpse.update(zip("xyz", corpse_pos))
        return DeletePlanner(json.dumps(data), radius=radius)

    def test_radius_boundary_is_horizontal_xz(self):
        self.assertIn("Within 100 units", self.planner_with((99.9, 0, 0)).reason("2000000001"))
        self.assertIsNone(self.planner_with((100, 0, 0)).reason("2000000001"))
        self.assertIn("Within 100 units", self.planner_with((60, 0, 79.9)).reason("2000000001"))
        self.assertIsNone(self.planner_with((60, 0, 80)).reason("2000000001"))
        # Height is ignored: far above or below the player but horizontally close stays protected.
        self.assertIn("Within 100 units", self.planner_with((10, 500, 10)).reason("2000000001"))
        self.assertIsNone(self.planner_with((0, 0, 25), radius=25).reason("2000000001"))
        for radius in (0, 24.9, 5001):
            with self.subTest(radius=radius), self.assertRaises(ValueError):
                self.planner_with((500, 0, 500), radius=radius)

    def test_unresolved_player_refuses_everything(self):
        planner = self.planner_with((500, 0, 500), player_pos=None)
        self.assertTrue(planner.candidates)
        self.assertTrue(all(c.reason for c in planner.candidates.values()))

    def test_model_radius_change_unmarks_objects_inside_it(self):
        model = EditorModel(save_text().encode())
        self.assertEqual(model.stage_deletes(["2000000001"])[0], 1)
        model.set_delete_radius(1000)
        self.assertEqual(model.staged_deletes(), set())
        self.assertIn("Within 1000 units", model.delete_planner.reason("2000000001"))

    def test_radius_change_matches_a_fresh_planner(self):
        def view(planner):
            return {ref: (c.kind, c.reason, c.hard, c.soft, c.root_ref, c.record_key,
                          None if c.group is None else (c.group.keys, c.group.hard, c.group.soft,
                                                        tuple(m.ref for m in c.group.members)))
                    for ref, c in planner.candidates.items()}

        planner = self.planner_with((60, 0, 79.9))
        for radius in (25, 100, 150, 5000, 100):
            with self.subTest(radius=radius):
                planner.set_radius(radius)
                self.assertEqual(view(planner), view(self.planner_with((60, 0, 79.9), radius=radius)))
        with self.assertRaises(ValueError):
            planner.set_radius(24.9)
        self.assertEqual(planner.radius, 100)


class CleanupDisabledTests(unittest.TestCase):
    def setUp(self):
        disabled = patch("es3_delete.CLEANUP_WRITES_ENABLED", False)
        disabled.start()
        self.addCleanup(disabled.stop)

    def test_cleanup_writes_are_disabled_everywhere(self):
        text = save_text()
        model = EditorModel(text.encode())
        self.assertEqual(model.stage_deletes(["2000000001"]), (0, [CLEANUP_DISABLED_REASON]))
        self.assertEqual(model.changes(), {})
        with self.assertRaisesRegex(ValueError, "disabled"):
            apply_deletes(text, ["2000000001"])
        with self.assertRaisesRegex(ValueError, "disabled"):
            serialize_document(text, {DELETE_PREFIX + "2000000001": True})
        self.assertEqual(apply_deletes(text, []), text)


class RecordOnlyVehicleTests(unittest.TestCase):
    def test_car_saved_only_in_its_record_is_a_vehicle_with_mounted_engine(self):
        car = obj("Vulture(Clone)1922", "9000000001", "9000000002")
        car["es3Prefab"] = {"prefabId": "8734799950597450027", "refs": {}}
        hinges = {key: {"__type": "GameObject", "_ES3Ref": f"91000000{i}1", "transformID": f"91000000{i}2",
                        "name": key, "components": [{"__type": "Transform", "_ES3Ref": f"91000000{i}2",
                                                     "goID": f"91000000{i}1", "parent": {"_ES3Ref": "9000000002"}}]}
                  for i, key in enumerate(("hinge_engine", "hinge_radiator", "hinge_exhaust"))}
        engine = obj("3.7L I6 145HP 292Nm Gasoline(Clone)2691", "9200000001", "9200000002",
                     parent=hinges["hinge_engine"]["transformID"])
        text = json.dumps({
            "Player": {"__type": WRAPPER, "value": {"objs": {"Player": obj("Player", "1111111111", "1111111112")}}},
            "Vulture(Clone)1922": {"__type": WRAPPER, "value": {"objs": {
                "Liquid": {"__type": "float", "value": 10}, "LiquidCapacity": {"__type": "float", "value": 61},
                "owner": car, **hinges}}},
            "radiator_small(Clone)77": {"__type": WRAPPER, "value": {"objs": {
                "owner": obj("radiator_small(Clone)77", "9300000001", "9300000002",
                             parent=hinges["hinge_radiator"]["transformID"])}}},
            "WildWasteland.LightSwitches.9000000001": {"__type": "bool", "value": True},
            "newGOArray_Items": {"__type": WRAPPER, "value": {"array": [engine]}},
            "newGOArray_Cars": {"__type": WRAPPER, "value": {"array": []}},
            "weaponsAmmoInGun": {"__type": WRAPPER, "value": {"objs": {"akms": {"__type": "int", "value": 3}}}},
        })
        document = inspect_document(text)
        self.assertEqual([v.name for v in document.vehicles], ["Vulture(Clone)1922"])
        self.assertEqual(document.items[0].location, "Attached to Vulture(Clone)1922 (Engine)")
        vehicle = document.vehicles[0]
        self.assertEqual(vehicle.fields, [])
        self.assertIn("read-only", " ".join(vehicle.warnings))
        self.assertFalse([f for f in document.fields if f.id.startswith("vehicle:9000000001:")])
        candidate = DeletePlanner(text).candidates["9000000001"]
        self.assertIsNone(candidate.hard)
        self.assertIn("Saved only in its own record", candidate.reason)
        self.assertIn("radiator_small(Clone)77", candidate.reason)
        for owned in (frozenset({("9000000001", car["name"])}),
                      frozenset({("9300000001", "radiator_small(Clone)77")})):
            with self.subTest(owned=owned), self.assertRaisesRegex(ValueError, "Owned"):
                apply_deletes(text, ["9000000001"], overrides={"9000000001"}, owned=owned)
        with self.assertRaisesRegex(ValueError, "Saved only in its own record"):
            apply_deletes(text, ["9000000001"])
        with patch("es3_delete.CLEANUP_WRITES_ENABLED", True):
            result = json.loads(apply_deletes(text, ["9000000001"], overrides={"9000000001"}))
        self.assertEqual(set(result), {"Player", "newGOArray_Items", "newGOArray_Cars", "weaponsAmmoInGun"})
        self.assertEqual(result["newGOArray_Items"]["value"]["array"], [])
        self.assertEqual(result["weaponsAmmoInGun"], json.loads(text)["weaponsAmmoInGun"])
        renamed = text.replace('"name": "Vulture(Clone)1922"', '"name": "Other(Clone)1"', 1)
        self.assertEqual(WorldTransforms(parse(renamed)).cars, [])


class WhereReferenceTests(unittest.TestCase):
    def test_where_matches_regex_reference(self):
        import re
        planner = DeletePlanner(save_text())

        def reference(token, spans):
            keys = []
            for match in re.finditer(r"(?<!\d)" + re.escape(token) + r"(?!\d)", planner.text):
                if any(s <= match.start() < e for s, e in spans):
                    continue
                key = next((k for (s, e), k in planner.member_spans.items() if s <= match.start() < e), "?")
                if key not in keys:
                    keys.append(key)
            return ", ".join(keys[:3]) + (" and more" if len(keys) > 3 else "")

        item = planner.candidates["3000000001"].group
        spans = [(planner.elements[id(m)].start, planner.elements[id(m)].end) for m in item.members]
        for token in ("3000000001", "300000000", "akms(Clone)9", "1111111111", "Clone", "WildWasteland", '"'):
            for chosen in ([], spans):
                with self.subTest(token=token, spans=bool(chosen)):
                    self.assertEqual(planner._where(token, chosen), reference(token, chosen))


if __name__ == "__main__":
    unittest.main()
