import json
import math
import os
import sys
import tempfile
import tkinter as tk
import tkinter.font as tkfont
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from es3_document import serialize_document
from native_gui import EditorGUI, main, map_item_kind, map_player_relation, newest_save_slot
from native_theme import PALETTES, THEME_LABELS
from test_es3_items import fixture
from test_es3_scalars import GAME
from test_es3_vehicles import synthetic_vehicle_save
from test_es3_world import pocket_save, synthetic_save
from test_native_storage import SLOT_SETTINGS
from windows_file_safety import replace_file


class NewestSaveSlotTests(unittest.TestCase):
    def test_includes_wild_wasteland_saves_and_ignores_sidecars_backups_and_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            world = "WW_save-" + "9d041a1862c245dd998de1ed9bd44d49"
            names = ["SaveGame1.es3", world + ".es3", "SaveSettings.es3", "WW_save-path-probe.es3",
                     world + ".es3.wwsave", world + ".es3.20261229T1Z.abc.original.bak",
                     "ww-location-history.es3"]
            for stamp, name in enumerate(names, start=1):
                (root / name).write_text("{}", encoding="utf-8")
                os.utime(root / name, ns=(stamp * 10**9, stamp * 10**9))
            self.assertEqual(newest_save_slot(root).name, world + ".es3")
            (root / (world + ".es3")).unlink()
            self.assertEqual(newest_save_slot(root).name, "SaveGame1.es3")
            (root / "SaveGame1.es3").unlink()
            self.assertIsNone(newest_save_slot(root))


class NativeGuiTests(unittest.TestCase):
    def test_onedrive_import_before_open_and_export_from_selected_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / "local"
            cloud = root / "OneDrive" / "Documents" / "My Games" / "Apocalypta"
            cloud.mkdir(parents=True)
            for name, content in (("SaveGame1.es3", GAME.encode("utf-8")),
                                  ("SaveSettings.es3", SLOT_SETTINGS)):
                (cloud / name).write_bytes(content)
            app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False)
            app.withdraw()
            try:
                with patch("native_gui.ONEDRIVE_SAVES", cloud), \
                        patch("native_gui.game_save_folder", return_value=local), \
                        patch("native_gui.filedialog.askdirectory", return_value=str(local)), \
                        patch("save_transfer.require_game_closed"), \
                        patch("native_gui.messagebox.askyesno", return_value=True), \
                        patch("native_gui.messagebox.showerror") as error:
                    self.button(app, "Import Saves from OneDrive").invoke()
                    error.assert_not_called()
                    self.assertIsNone(app.model)
                    self.assertEqual((local / "SaveGame1.es3").read_bytes(), GAME.encode("utf-8"))
                    self.assertIn("Imported 2", app.status_var.get())
                    app.open_path(local / "SaveGame1.es3")
                    self.button(app, "Export Saves to OneDrive").invoke()
                    self.assertIn("Exported 2", app.status_var.get())
                    self.assertEqual(sorted(p.name for p in cloud.iterdir()),
                                     ["SaveGame1.es3", "SaveSettings.es3"])
                    error.assert_not_called()
            finally:
                app.destroy()

    def test_onedrive_buttons_and_unsaved_drafts_block_transfer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(GAME.encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False)
            app.withdraw()
            try:
                app.open_path(path)
                app.model.drafts["Player.Health"] = "75"
                for label in ("Export Saves to OneDrive", "Import Saves from OneDrive"):
                    with patch("native_gui.prepare_transfer") as prepare, \
                            patch("native_gui.messagebox.showerror") as error:
                        self.button(app, label).invoke()
                        prepare.assert_not_called()
                        error.assert_called_once()
            finally:
                app.destroy()

    def test_map_relative_distance_and_axis_bearing(self):
        player = {"x": 10, "z": 20}
        for point, distance, direction, bearing in (
            ({"x": 13, "z": 24}, "5.00", "+X / +Z", "36.87"),
            ({"x": 10, "z": 15}, "5.00", "-Z (down)", "180.00"),
            ({"x": 5, "z": 20}, "5.00", "-X (left)", "270.00"),
        ):
            relation = map_player_relation(point, player)
            self.assertIn(distance + " world units", relation)
            self.assertIn(direction, relation)
            self.assertIn(bearing + " deg", relation)
        self.assertIn("same X/Z", map_player_relation(player, player))
        self.assertIn("player position unresolved", map_player_relation(player, None))
        self.assertIn("item position unresolved", map_player_relation(None, player))
        extreme = map_player_relation({"x": 1.7e308, "z": 0}, {"x": -1.7e308, "z": 0})
        self.assertIn("beyond numeric range", extreme)
        self.assertIn("90.00 deg", extreme)

    def test_map_icons_and_selection_measurements(self):
        names = ("ammo_box_22", "first_aid_1", "Water_Can_Plastic", "Lizard_cooked",
                 "akms(Clone)50", "radiator_medium", "Repairbox_Small", "unknown")
        kinds = ("ammo", "medical", "liquid", "food", "weapon", "part", "tool", "other")
        for name, kind in zip(names, kinds):
            self.assertEqual(map_item_kind(name), kind)
        self.assertEqual(map_item_kind("3L I5 87HP 172Nm Diesel"), "part")
        # Car parts added in the HotRod Pack update (build 27533858) use the part icon.
        for name in ("grimrod_door_L(Clone)3", "cutthroat_hood", "turbo_triplethreat",
                     "supercharger_8", "gauge_fuel_level", "duke_seat_rear", "bumper_16"):
            self.assertEqual(map_item_kind(name), "part", name)
        self.assertEqual(map_item_kind("bedroll"), "other")
        self.assertEqual(map_item_kind("unknown", "Weapon"), "weapon")
        with tempfile.TemporaryDirectory() as directory:
            data = json.loads(synthetic_save())
            items = data["newGOArray_Items"]["value"]["array"]
            items[:] = items[:1]
            template = json.loads(json.dumps(items[0]))
            for index, name in enumerate(names):
                item = json.loads(json.dumps(template))
                item.update(name=name, _ES3Ref=f"item{index}", transformID=f"transform{index}")
                item["components"][0].update(
                    _ES3Ref=f"transform{index}", goID=f"item{index}", parent=None,
                    localPosition={"x": 13 + index * 10, "y": 0, "z": 24})
                if index == 0:
                    items[0] = item
                else:
                    items.append(item)
            data["Player"]["value"]["objs"]["Player"]["components"][0]["localPosition"] = {
                "x": 10, "y": 0, "z": 20}
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(data).encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("Item Map")
                app.update()
                canvas = app.map_canvas
                for kind in kinds:
                    self.assertTrue(canvas.find_withtag("icon-" + kind))
                self.assertTrue(any(canvas.type(item) == "text" and canvas.itemcget(item, "text") == "PLAYER"
                                    for item in canvas.find_withtag("player")))
                self.assertGreater(canvas.coords("player")[2] - canvas.coords("player")[0],
                                   canvas.coords("item0")[2] - canvas.coords("item0")[0])
                tree = self.descendant(app.task_frame, "Treeview")
                tree.selection_set("0")
                app.update()
                for _ in range(3):
                    self.button(app, "Zoom in").invoke()
                tree.selection_set("1")
                app.update()
                coords = canvas.coords("item0")
                canvas.event_generate("<Button-1>", x=int((coords[0] + coords[2]) / 2),
                                      y=int((coords[1] + coords[3]) / 2))
                app.update()
                self.assertEqual(tree.selection(), ("0",))
                details = canvas.master.master.master.grid_slaves(row=4)[0]
                self.assertIn("5.00 world units", details.cget("text"))
                self.assertIn("+X / +Z", details.cget("text"))
                self.assertIn("36.87 deg", details.cget("text"))
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    @staticmethod
    def button(root, text):
        widgets = [root]
        while widgets:
            widget = widgets.pop()
            if widget.winfo_class() == "TButton" and widget.cget("text") == text:
                return widget
            widgets.extend(widget.winfo_children())
        raise AssertionError(f"Missing button: {text}")

    @staticmethod
    def descendant(root, widget_class):
        widgets = [root]
        while widgets:
            widget = widgets.pop()
            if widget.winfo_class() == widget_class:
                return widget
            widgets.extend(widget.winfo_children())
        raise AssertionError(f"Missing widget: {widget_class}")

    @staticmethod
    def fully_visible_markers(canvas):
        # The first canvas item of each marker tag is its circle; require the whole circle on screen.
        width, height = canvas.winfo_width(), canvas.winfo_height()
        tags = {tag for item in canvas.find_withtag("map-marker") for tag in canvas.gettags(item)
                if tag == "player" or tag.startswith("item")}
        return sorted(tag for tag in tags
                      if (lambda c: c and c[0] >= 0 and c[1] >= 0 and c[2] <= width and c[3] <= height)(
                          canvas.coords(tag)))

    def test_map_drag_keeps_a_marker_on_screen_at_diagonal_extremes(self):
        data = json.loads(synthetic_save())
        items = data["newGOArray_Items"]["value"]["array"]
        # Opposite corners: clamping X and Z separately could center on an empty corner.
        corners = ((-100, 100), (100, -100), (-100, 100), (100, -100))
        for item, (x, z) in zip(items, corners):
            item["components"][0].update(parent=None, localPosition={"x": x, "y": 0, "z": z})
        data["Player"]["value"]["objs"]["Player"]["components"][0]["localPosition"] = {"x": -100, "y": 0, "z": 100}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(data).encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("Item Map")
                app.update()
                canvas = app.map_canvas
                for _ in range(4):
                    self.button(app, "Zoom in").invoke()
                start = (canvas.winfo_width() // 2, canvas.winfo_height() // 2)
                for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                    with self.subTest(direction=(dx, dy)):
                        canvas.event_generate("<ButtonPress-1>", x=start[0], y=start[1])
                        for step in range(1, 6):
                            canvas.event_generate("<B1-Motion>", x=start[0] + dx * 5000 * step,
                                                  y=start[1] + dy * 5000 * step)
                        canvas.event_generate("<ButtonRelease-1>", x=start[0] + dx * 25000,
                                              y=start[1] + dy * 25000)
                        self.assertTrue(self.fully_visible_markers(canvas))
                        self.assertEqual(canvas.cget("cursor"), "")
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()
    def test_only_normal_entry_point_requests_maximized_start(self):
        with patch.object(sys, "argv", ["native_gui.py"]), \
                patch("native_gui.ctypes.windll") as windows, \
                patch("native_gui.EditorGUI") as editor:
            main()
        windows.shcore.SetProcessDpiAwareness.assert_called_once_with(1)
        editor.assert_called_once_with(start_zoomed=True)
        editor.return_value.mainloop.assert_called_once_with()

    def test_startup_zoom_is_opt_in_and_falls_back_to_fixed_geometry(self):
        calls = []

        def unavailable_zoom(app, value=None):
            if value == "zoomed":
                calls.append(app.winfo_ismapped())
                raise tk.TclError("zoom unavailable")
            return tk.Tk.state(app, value)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(EditorGUI, "state", unavailable_zoom):
                app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False)
                app.withdraw()
                try:
                    self.assertEqual(calls, [])
                finally:
                    app.destroy()
                app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False,
                                start_zoomed=True)
                app.withdraw()
                try:
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0], 0)
                    app.update_idletasks()
                    self.assertTrue(app.geometry().startswith("1280x720"))
                finally:
                    app.destroy()

    @unittest.skipUnless(sys.platform == "win32", "Windows maximized window behavior")
    def test_maximized_large_font_layout_matches_manually_maximized_window(self):
        original_init = tk.Tk.__init__

        def transparent_init(app, *args, **kwargs):
            original_init(app, *args, **kwargs)
            app.attributes("-alpha", 0.0)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            measurements = []
            with patch.object(tk.Tk, "__init__", transparent_init):
                for start_zoomed in (False, True):
                    app = EditorGUI(root / f"settings-{start_zoomed}.json", root / "legacy",
                                    startup_path=path, discover_latest=False, start_zoomed=start_zoomed)
                    try:
                        if app.winfo_screenwidth() < 1920 or app.winfo_screenheight() < 1080:
                            self.skipTest("Requires a screen of at least 1920x1080")
                        if not start_zoomed:
                            app.state("zoomed")
                        app.update()
                        self.assertEqual(app.state(), "zoomed")
                        app._base_font_sizes["TkDefaultFont"] = 16
                        results = []
                        for size in (80, 140):
                            app.settings["fontSize"] = size
                            app._theme()
                            app.update()
                            tree = app.tree
                            rowheight = int(ttk.Style(app).lookup("Treeview", "rowheight"))
                            linespace = tkfont.nametofont("TkDefaultFont", root=app).metrics("linespace")
                            rows = [row for group in tree.get_children()
                                    for row in (group, *tree.get_children(group)) if tree.bbox(row)]
                            self.assertGreaterEqual(len(rows), 3)
                            self.assertGreaterEqual(rowheight, linespace + 6)
                            self.assertEqual(app.outer_canvas.xview(), (0.0, 1.0))
                            self.assertEqual(tree.xview(), (0.0, 1.0))
                            results.append((app.winfo_width(), app.winfo_height(),
                                            tree.winfo_width(), tree.winfo_height(), rowheight, len(rows)))
                        measurements.append(results)
                    finally:
                        app.destroy()
            self.assertEqual(measurements[0], measurements[1])
            self.assertEqual(path.read_bytes(), original)

    def test_synthetic_open_drafts_bulk_save_and_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(GAME.encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                self.assertIsNotNone(app.model)
                self.assertEqual(len(list(root.glob("*.original.bak"))), 1)
                self.button(app, "Maximize All").invoke()
                self.assertEqual(app.model.changes()["Ammo.ammo_9mm"], 999)
                self.assertEqual(app.model.changes()["Ammo.ammo_22caliber_capacity"], 999)
                self.assertEqual(app.model.changes()["Ammo.armor"], 250)
                original = path.read_bytes()
                app.change_font(-10)
                self.assertEqual(path.read_bytes(), original)
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.assertTrue(app.save())
                self.assertNotEqual(path.read_bytes(), original)
                for task in ("Vehicles", "Saved Items", "Item Map", "Settings", "Player & Supplies"):
                    self.button(app, task).invoke()
                    app.update()
                    self.assertEqual(app.active_task, task)
                self.assertEqual(app.storage.settings()["fontSize"], 90)
            finally:
                app.destroy()

    def test_browse_starts_in_game_save_folder_when_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "AppData" / "LocalLow" / "SawyerK Games" / "Apocalypter"
            app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False)
            app.withdraw()
            try:
                with patch.dict(os.environ, {"USERPROFILE": str(root)}), \
                        patch("native_gui.filedialog.askopenfilename", return_value="") as dialog:
                    app.browse()
                    self.assertNotIn("initialdir", dialog.call_args.kwargs)
                    folder.mkdir(parents=True)
                    app.browse()
                    self.assertEqual(dialog.call_args.kwargs["initialdir"], str(folder))
                    self.assertIsNone(app.model)
            finally:
                app.destroy()

    def test_ui_keeps_invalid_draft_across_tasks_and_refuses_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.tree.selection_set("field|Player.Health")
                app._selected()
                editor = app.detail.winfo_children()[0]
                entry = next(child for child in editor.winfo_children() if child.winfo_class() == "TEntry")
                entry.delete(0, "end")
                entry.insert(0, "invalid")
                app.show_task("Settings")
                app.show_task("Player & Supplies")
                self.assertEqual(app.model.drafts["Player.Health"], "invalid")
                with patch("native_gui.messagebox.showerror") as error:
                    self.assertFalse(app.save())
                error.assert_called_once()
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_custom_targets_are_persistent_and_invalid_targets_do_not_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(GAME.encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                targets = {"ammo": 432, "consumables": 300, "nuts": 4567, "liquids": 50}
                app.settings = app.storage.update_settings({"targets": targets})
                app._maximize()
                self.assertEqual(app.model.changes()["Ammo.ammo_9mm"], 432)
                self.assertEqual(app.storage.settings()["targets"], targets)
                app.model.drafts.clear()
                app.settings["targets"]["ammo"] = -1
                with patch("native_gui.messagebox.showerror") as error:
                    app._maximize()
                error.assert_called_once()
                self.assertEqual(app.model.drafts, {})
            finally:
                app.destroy()
            restarted = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            restarted.withdraw()
            try:
                restarted.update()
                self.assertEqual(restarted.settings["targets"], targets)
                self.button(restarted, "Maximize All").invoke()
                self.assertEqual(restarted.model.changes()["Ammo.ammo_9mm"], 432)
            finally:
                restarted.destroy()

    def test_disabling_autosave_cancels_pending_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.autosave_var.set(True)
                app.set_autosave()
                app.model.stage("Player.Health", "75")
                app.schedule_autosave()
                self.assertIsNotNone(app.pending_autosave)
                app.autosave_var.set(False)
                app.set_autosave()
                self.assertIsNone(app.pending_autosave)
                app._autosave()
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
            finally:
                app.destroy()

    def test_canceling_manual_save_cancels_pending_autosave(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.autosave_var.set(True)
                app.set_autosave()
                app.model.stage("Player.Health", "75")
                app.schedule_autosave()
                with patch("native_gui.messagebox.askyesno", return_value=False):
                    self.assertFalse(app.save())
                self.assertIsNone(app.pending_autosave)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_numeric_typing_does_not_schedule_until_committed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.autosave_var.set(True)
                app.set_autosave()
                app.tree.selection_set("field|Player.Health")
                app._selected()
                editor = app.detail.winfo_children()[0]
                entry = next(child for child in editor.winfo_children() if child.winfo_class() == "TEntry")
                entry.delete(0, "end")
                entry.insert(0, "75")
                self.assertIsNone(app.pending_autosave)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                self.assertEqual(path.read_bytes(), original)
                app.schedule_autosave()
                app.after_cancel(app.pending_autosave)
                app._autosave()
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                self.assertIn("committed", app.status_var.get())
                entry.event_generate("<FocusOut>")
                app.update()
                self.assertNotIn("Player.Health", app.uncommitted)
                app.save(automatic=True)
                self.assertIn(b'"float"75', path.read_bytes())
            finally:
                app.destroy()

    def test_committed_save_with_cleanup_warning_pauses_autosave(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(GAME.encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               app.autosave_var.set(True)
               app.set_autosave()
               app.model.stage("Player.Health", "75")
               with patch("native_storage._retain", return_value="synthetic cleanup failure"):
                   self.assertTrue(app.save(automatic=True))
               self.assertIn(b'"float"75', path.read_bytes())
               self.assertEqual(app.model.changes(), {})
               self.assertTrue(app.autosave_failed)
               self.assertIn("Save succeeded", app.status_var.get())
               self.assertIn("cleanup", app.status_var.get())
               app.schedule_autosave()
               self.assertIsNone(app.pending_autosave)
            finally:
               app.destroy()

    def test_slot_date_replacement_failure_reports_saved_slot_and_preserves_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            settings = root / "SaveSettings.es3"
            settings.write_bytes(SLOT_SETTINGS)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.model.stage("Player.Health", "75")
                for edited, name in ((True, "SaveGame10.es3"), (False, "SaveGame11.es3")):
                    export = root / name
                    with patch("native_gui.filedialog.asksaveasfilename", return_value=str(export)):
                        app.export_copy(edited=edited)
                    self.assertTrue(export.is_file())
                    self.assertEqual(settings.read_bytes(), SLOT_SETTINGS)
                    self.assertEqual(list(root.glob("SaveSettings.es3.*.original.bak")), [])
                    self.assertEqual(path.read_bytes(), original)

                def replace(temporary, destination):
                    if destination == settings:
                        self.assertIn(b'"float"75', path.read_bytes())
                        raise OSError("synthetic settings replacement failure")
                    replace_file(temporary, destination)

                with patch("native_storage.replace_file", side_effect=replace), \
                        patch("native_gui.messagebox.askyesno", return_value=True):
                    self.assertTrue(app.save())
                self.assertEqual(app.model.changes(), {})
                self.assertIn("Saved changes. Load-menu date not updated:", app.status_var.get())
                self.assertIn("synthetic settings replacement failure", app.status_var.get())
                self.assertEqual(settings.read_bytes(), SLOT_SETTINGS)
                self.assertEqual([backup.read_bytes() for backup in
                                  root.glob("SaveSettings.es3.*.original.bak")], [SLOT_SETTINGS])
            finally:
                app.destroy()

    def test_autosave_failure_stops_retries_until_reenabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.autosave_var.set(True)
                app.set_autosave()
                app.model.stage("Player.Health", "75")
                with patch.object(app.storage, "save", side_effect=OSError("synthetic failure")) as save:
                    app._autosave()
                    self.assertTrue(app.autosave_failed)
                    app.schedule_autosave()
                    self.assertIsNone(app.pending_autosave)
                    save.assert_called_once()
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                app.autosave_var.set(False)
                app.set_autosave()
                app.autosave_var.set(True)
                app.set_autosave()
                self.assertFalse(app.autosave_failed)
                self.assertIsNotNone(app.pending_autosave)
                app.after_cancel(app.pending_autosave)
            finally:
                app.destroy()

    def test_theme_and_size_changes_persist_without_writing_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.filter_var.set("Health")
                app._refresh_tree()
                app.tree.selection_set("field|Player.Health")
                app._selected()
                tree = app.tree
                entry = self.descendant(app.detail, "TEntry")
                entry.delete(0, "end")
                entry.insert(0, "75")
                for label in THEME_LABELS.values():
                    for dark in (False, True):
                        app.theme_var.set(label)
                        app.dark_var.set(dark)
                        app.set_appearance()
                        self.assertEqual(app.storage.settings()["dark"], dark)
                        self.assertEqual(THEME_LABELS[app.storage.settings()["worldTheme"]], label)
                        self.assertIs(app.tree, tree)
                        self.assertEqual(app.filter_var.get(), "Health")
                        self.assertEqual(app.tree.selection(), ("field|Player.Health",))
                        self.assertEqual(entry.get(), "75")
                        self.assertEqual(app.detail_canvas.cget("background"), app.colors["canvas"])
                for _ in range(3):
                    app.change_font(-10)
                small = tkfont.nametofont("TkDefaultFont", root=app).measure("Save changes")
                small_column = int(tree.column("#0", "minwidth"))
                self.assertEqual(app.settings["fontSize"], 80)
                for _ in range(7):
                    app.change_font(10)
                large = tkfont.nametofont("TkDefaultFont", root=app).measure("Save changes")
                self.assertEqual(app.settings["fontSize"], 140)
                self.assertGreater(large, small)
                self.assertGreater(int(tree.column("#0", "minwidth")), small_column)
                app.show_task("Item Map")
                map_canvas = app.map_canvas
                app.dark_var.set(False)
                app.set_appearance()
                self.assertIs(app.map_canvas, map_canvas)
                self.assertEqual(map_canvas.cget("background"), app.colors["entry"])
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_theme_readonly_controls_have_contrast_in_all_palettes(self):
        def luminance(color):
            channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                      for value in channels]
            return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = EditorGUI(root / "settings.json", root / "legacy", discover_latest=False)
            app.withdraw()
            try:
                for world, dark in PALETTES:
                    app.theme_var.set(THEME_LABELS[world])
                    app.dark_var.set(dark)
                    app.set_appearance()
                    style = ttk.Style(app)
                    ink, entry = app.colors["ink"], app.colors["entry"]
                    self.assertEqual(style.lookup("TCombobox", "fieldbackground", ["readonly"]), entry)
                    self.assertEqual(style.lookup("TCombobox", "foreground", ["readonly"]), ink)
                    for name in ("TCombobox", "TMenubutton", "TScrollbar", "TSpinbox"):
                        self.assertEqual(style.lookup(name, "arrowcolor"), ink)

                    def ratio(foreground, background):
                        light, dark_value = sorted((luminance(foreground), luminance(background)), reverse=True)
                        return (light + 0.05) / (dark_value + 0.05)

                    for name in ("TEntry", "TSpinbox", "TCombobox"):
                        for state in ([], ["readonly"], ["disabled"], ["focus"]):
                            with self.subTest(world=world, dark=dark, widget=name, state=state):
                                foreground = style.lookup(name, "foreground", state)
                                background = style.lookup(name, "fieldbackground", state)
                                self.assertGreaterEqual(ratio(foreground, background), 4.5)
                        self.assertEqual(style.lookup(name, "insertcolor"), ink)
                        self.assertGreaterEqual(ratio(style.lookup(name, "selectforeground", ["!focus"]),
                                                      style.lookup(name, "selectbackground", ["!focus"])), 4.5)
                    combo = ttk.Combobox(app, values=("a",))
                    popdown = app.tk.call("ttk::combobox::PopdownWindow", combo)
                    listbox = f"{popdown}.f.l"
                    self.assertEqual(app.tk.call(listbox, "cget", "-background"), entry)
                    self.assertEqual(app.tk.call(listbox, "cget", "-foreground"), ink)
                    combo.destroy()
                    self.assertGreaterEqual(ratio(ink, entry), 4.5)
            finally:
                app.destroy()

    def test_tree_rows_fit_large_default_fonts_at_both_size_extremes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(GAME.encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               app._base_font_sizes["TkDefaultFont"] = 16
               for target in (80, 140):
                   while app.settings["fontSize"] != target:
                       app.change_font(10 if app.settings["fontSize"] < target else -10)
                   font = tkfont.nametofont("TkDefaultFont", root=app)
                   rowheight = int(ttk.Style(app).lookup("Treeview", "rowheight"))
                   self.assertGreaterEqual(rowheight, font.metrics("linespace") + 6)
            finally:
               app.destroy()

    def test_export_and_reset_keep_original_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.model.stage("Player.Health", "75")
                output = root / "copy.es3"
                with patch("native_gui.filedialog.asksaveasfilename", return_value=str(output)):
                    app.export_copy(edited=True)
                self.assertIn(b'"float"75', output.read_bytes())
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                with patch("native_gui.filedialog.asksaveasfilename", return_value=str(path)):
                    with patch("native_gui.messagebox.showerror") as error:
                        app.export_copy(edited=True)
                error.assert_called_once()
                self.assertEqual(path.read_bytes(), original)
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    app.reset_drafts()
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_empty_lists_point_to_the_file_that_has_their_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            world = root / "SaveGame1.es3"
            world.write_text(synthetic_save(), encoding="utf-8")
            settings = root / "SaveSettings.es3"
            settings.write_bytes(SLOT_SETTINGS)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=world, discover_latest=False)
            app.withdraw()

            def guidance():
                return " ".join(child.cget("text") for child in app.detail.winfo_children())

            try:
                app.update()
                self.button(app, "Settings").invoke()
                self.assertIn("Read-only preview", guidance())
                self.assertEqual(float(app.tree.set("preview|FOV", "value")), 60)
                app.tree.selection_set("preview|FOV")
                app.update()
                self.assertEqual(Path(app.path_var.get()), world)
                self.assertFalse(app.model.changes())
                self.assertEqual(list(root.glob("SaveSettings.es3.*.original.bak")), [])
                self.assertIn("Open SaveSettings.es3", guidance())
                app.filter_var.set("not a setting")
                app._refresh_tree()
                self.assertFalse(app.tree.get_children())
                app.filter_var.set("field of view")
                app._refresh_tree()
                self.assertTrue(app.tree.exists("preview|FOV"))
                self.button(app, "Open SaveSettings.es3").invoke()
                app.update()
                self.assertEqual(Path(app.path_var.get()), settings)
                self.assertEqual(app.active_task, "Settings")
                self.assertTrue(app.tree.exists("field|FOV"))
                self.assertEqual(guidance(), "")
                for task in ("Player & Supplies", "Vehicles", "Saved Items"):
                    self.button(app, task).invoke()
                    self.assertIn("SaveSettings.es3 holds only game settings", guidance())
                with patch("native_gui.game_save_folder", return_value=root):
                    self.button(app, "Load newest save").invoke()
                app.update()
                self.assertEqual(Path(app.path_var.get()), world)
                self.assertTrue(app.tree.get_children())
                self.assertEqual(guidance(), "")
                settings.write_bytes(bytes(32))
                self.button(app, "Settings").invoke()
                self.assertIn("only zero bytes", guidance())
                self.assertFalse(app.tree.get_children())
                self.assertEqual(Path(app.path_var.get()), world)
                settings.unlink()
                self.button(app, "Settings").invoke()
                self.assertIn("SaveSettings.es3 was not found", guidance())
                with self.assertRaises(AssertionError):
                    self.button(app, "Open SaveSettings.es3")
                # The --smoke-test path sets the model without filling the path box.
                app.storage.source = None
                app.path_var.set("")
                self.button(app, "Settings").invoke()
                self.assertIn("This file has no game settings", guidance())
                self.assertEqual(app.status_var.get(), "The save is open; no unsaved changes.")
            finally:
                app.destroy()

    def test_settings_preview_preserves_unsaved_world_edits_on_cancel(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            world = root / ("WW_save-" + "a" * 32 + ".es3")
            world.write_text(GAME, encoding="utf-8")
            settings = root / "SaveSettings.es3"
            settings.write_bytes(SLOT_SETTINGS)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=world, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.model.stage("Player.Health", "75")
                self.button(app, "Settings").invoke()
                self.assertTrue(app.tree.exists("preview|FOV"))
                with patch("native_gui.messagebox.askyesno", return_value=False) as confirm:
                    self.button(app, "Open SaveSettings.es3").invoke()
                    confirm.assert_called_once()
                self.assertEqual(app.storage.source.path, world)
                self.assertEqual(app.model.changes(), {"Player.Health": 75})
                self.assertEqual(settings.read_bytes(), SLOT_SETTINGS)
            finally:
                app.destroy()

    def test_switching_tasks_replaces_stale_action_messages_with_save_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = synthetic_save()
            path.write_text(original, encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings["autosave"] = False
                self.button(app, "World Cleanup").invoke()
                app.update()
                spin = self.descendant(app.task_frame, "TSpinbox")
                spin.event_generate("<FocusOut>")
                self.assertEqual(app.status_var.get(), "SaveGame1.es3 is open; no unsaved changes.")
                spin.delete(0, "end")
                spin.insert(0, "25")
                spin.event_generate("<FocusOut>")
                self.assertEqual(app.status_var.get(), "Protection radius set to 25 units.")
                app.status_var.set("Marker")
                spin.event_generate("<FocusOut>")
                self.assertEqual(app.status_var.get(), "Marker")
                spin.event_generate("<<Increment>>")
                spin.delete(0, "end")
                spin.insert(0, "50")
                self.button(app, "Settings").invoke()
                app.update()
                self.assertEqual(app.status_var.get(), "SaveGame1.es3 is open; no unsaved changes.")
                self.assertEqual(app.model.delete_planner.radius, 25)
                app.model.stage("Player.Health", "75")
                self.button(app, "Player & Supplies").invoke()
                self.assertEqual(app.status_var.get(),
                                 "1 unsaved change in SaveGame1.es3; choose Save changes to apply.")
                app.model.stage("Player.Health", "not a number")
                self.button(app, "Vehicles").invoke()
                self.assertEqual(app.status_var.get(), "An invalid draft blocks saving until it is corrected.")
                self.assertEqual(path.read_text(encoding="utf-8"), original)
            finally:
                app.destroy()

    def test_home_and_end_jump_to_first_and_last_rows_in_every_list(self):
        from test_es3_delete import save_text
        from native_gui import tree_rows

        def press(app, tree, key):
            tree.focus_force()
            app.update()
            tree.event_generate(key)
            app.update()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            items_path = root / "SaveGame1.es3"
            items_path.write_text(synthetic_save(), encoding="utf-8")
            cleanup_path = root / "SaveGame2.es3"
            cleanup_path.write_text(save_text(), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=items_path,
                            discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("Saved Items")
                app.update()
                tree = app.tree
                self.assertFalse(app.group_items.get())
                self.assertTrue(all(row.startswith("item|") for row in tree.get_children()))
                app.group_items.set(True)
                app._refresh_tree()
                rows = tree_rows(tree)
                self.assertGreater(len(rows), len(tree.get_children()))
                press(app, tree, "<End>")
                self.assertEqual(tree.selection(), (rows[-1],))
                self.assertEqual(tree.focus(), rows[-1])
                press(app, tree, "<Home>")
                self.assertEqual(tree.selection(), (rows[0],))
                for row in tree.get_children():
                    tree.item(row, open=False)
                press(app, tree, "<Control-End>")
                self.assertEqual(tree.selection(), (tree.get_children()[-1],))
                press(app, tree, "<Shift-Home>")
                self.assertEqual(tree.selection(), (tree.get_children()[0],))

                app.show_task("Item Map")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                press(app, tree, "<End>")
                self.assertEqual(tree.selection(), (tree.get_children()[-1],))
                press(app, tree, "<Home>")
                self.assertEqual(tree.selection(), (tree.get_children()[0],))
                self.assertFalse(self.button(app, "Zoom to selected object").instate(["disabled"]))

                app.open_path(cleanup_path)
                app.show_task("World Cleanup")
                app.update()
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                rows = list(tree.get_children())
                self.assertGreater(len(rows), 2)
                press(app, tree, "<End>")
                self.assertEqual(tree.selection(), (rows[-1],))
                tree.selection_set(rows[1])
                tree.focus(rows[1])
                press(app, tree, "<Shift-End>")
                self.assertEqual(tree.selection(), tuple(rows[1:]))
                press(app, tree, "<Shift-Home>")
                self.assertEqual(tree.selection(), tuple(rows[:2]))
                self.assertEqual(tree.focus(), rows[1])
                self.assertEqual(app.model.changes(), {})
            finally:
                app.destroy()

    def test_right_click_copies_clicked_cell_or_row_without_changing_cleanup_selection(self):
        from test_es3_delete import save_text

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_text(save_text(), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("World Cleanup")
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                tree.selection_set(("4000000001", "6000000001"))
                selected = tree.selection()
                row = "3000000001"
                tree.see(row)
                app.update()
                for column, action, expected in (
                    ("#0", "Copy Cell", "bandage_1(Clone)8"),
                    ("distance", "Copy Cell", "707"),
                    ("kind", "Copy Row", "bandage_1(Clone)8\titem\t707\tCan delete"),
                ):
                    with self.subTest(column=column), patch.object(tk.Menu, "tk_popup", autospec=True) as popup, \
                            patch.object(app, "clipboard_clear") as clear, patch.object(app, "clipboard_append") as copy:
                        x, y, w, h = tree.bbox(row, column)
                        tree.event_generate("<Button-3>", x=x + w // 2, y=y + h // 2)
                        popup.assert_called_once()
                        clear.assert_not_called()
                        popup.call_args.args[0].invoke(action)
                        clear.assert_called_once()
                        copy.assert_called_once_with(expected)
                        self.assertEqual(tree.selection(), selected)
                with patch.object(tk.Menu, "tk_popup") as popup:
                    tree.event_generate("<Button-3>", x=30, y=8)
                    tree.event_generate("<Button-3>", x=30, y=tree.winfo_height() - 2)
                    popup.assert_not_called()
                self.assertFalse(app.model.changes())
            finally:
                app.destroy()

    def test_vehicle_and_item_header_sort_is_numeric_and_survives_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_text(synthetic_vehicle_save(), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.editable_only.set(False)
                for task in ("Vehicles", "Saved Items"):
                    app.show_task(task)
                    tree = app.tree
                    first, second = tree.get_children()
                    tree.selection_set(first)
                    tree.set(first, "value", "10")
                    tree.set(second, "value", "2")
                    for column, ascending in (("#0", (first, second) if task == "Vehicles" else (second, first)),
                                              ("value", (second, first)), ("location", (first, second))):
                        with self.subTest(task=task, column=column):
                            app.tk.call(tree.heading(column, "command"))
                            self.assertEqual(tree.get_children(), ascending)
                            self.assertTrue(tree.heading(column, "text").endswith("\u25b2"))
                            app.tk.call(tree.heading(column, "command"))
                            self.assertEqual(tree.get_children(), ascending[::-1])
                            self.assertEqual(tree.selection(), (first,))
                    app.filter_var.set("Clone")
                    app._refresh_tree()
                    self.assertEqual(tree.heading("location", "text"), "Source/Notes \u25bc")
                    self.assertEqual(tree.get_children(), (second, first))
                    self.assertEqual(tree.selection(), (first,))
                app.group_items.set(True)
                app._refresh_tree()
                self.assertEqual((tree.parent(second), tree.parent(first)), tree.get_children())
                app.tk.call(tree.heading("value", "command"))
                self.assertTrue(tree.parent(first))
                self.assertTrue(tree.parent(second))
                app.show_task("Vehicles")
                self.assertEqual(app.tree.heading("location", "text"), "Source/Notes \u25bc")
                self.assertFalse(app.model.changes())
            finally:
                app.destroy()

    def test_vehicle_and_item_delete_share_group_warning_unmark_and_save_refresh(self):
        from test_es3_delete import obj, save_text
        data = json.loads(save_text())
        car = data["newGOArray_Cars"]["value"]["array"][0]
        data["newGOArray_Items"]["value"]["array"].append(
            obj("wheel(Clone)22", "8200000001", "8200000002", parent=car["transformID"]))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(data).encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings["autosave"] = False
                app.editable_only.set(False)
                app.show_task("Vehicles")
                vehicle_row = app.tree.get_children()[0]
                app.tree.selection_set(vehicle_row)
                app.update()
                with patch("native_gui.messagebox.askyesno", return_value=False) as ask:
                    self.button(app, "Delete selected...").invoke()
                    self.assertEqual(ask.call_args.kwargs["default"], "no")
                    self.assertIn(car["name"], ask.call_args.args[1])
                    self.assertIn("wheel(Clone)22", ask.call_args.args[1])
                self.assertFalse(app.model.changes())
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Delete selected...").invoke()
                self.assertEqual(app.model.changes(), {"delete:8000000001": "override"})
                app.show_task("Saved Items")
                part_row = "item|" + next(i.id for i in app.model.document.items if i.object.ref == "8200000001")
                app.group_items.set(True)
                app._refresh_tree()
                app.tk.call(app.tree.heading("value", "command"))
                bandage = "item|item:3000000001:1"
                self.assertEqual(app.tree.get_children(app.tree.parent(bandage))[-1], bandage)
                app.tree.selection_set(part_row)
                app.update()
                self.button(app, "Unmark selected").invoke()
                self.assertFalse(app.model.changes())
                with patch("native_gui.messagebox.askyesno", return_value=True) as ask, \
                        patch("native_gui.messagebox.showerror", side_effect=AssertionError):
                    self.button(app, "Delete selected...").invoke()
                    self.assertIn(car["name"], ask.call_args.args[1])
                    self.assertEqual(path.read_bytes(), original)
                    self.assertTrue(app.save())
                app.update()
                self.assertFalse(app.tree.exists(part_row))
                app.show_task("Vehicles")
                self.assertFalse(app.tree.exists(vehicle_row))
                self.assertTrue(any(b.read_bytes() == original for b in root.glob("*.original.bak")))
            finally:
                app.destroy()

    def test_manual_owned_vehicle_protects_parts_across_tasks_and_reopens(self):
        from test_es3_delete import obj, save_text
        data = json.loads(save_text())
        car = data["newGOArray_Cars"]["value"]["array"][0]
        data["newGOArray_Items"]["value"]["array"].append(
            obj("wheel(Clone)22", "8200000001", "8200000002", parent=car["transformID"]))
        with tempfile.TemporaryDirectory() as directory, \
                patch("native_gui.messagebox.showerror", side_effect=AssertionError):
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(data).encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "profile", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("Vehicles")
                row, = app.tree.get_children()
                app.tree.selection_set(row)
                app.update()
                app.settings["autosave"] = True
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Delete selected...").invoke()
                self.assertIsNotNone(app.pending_autosave)
                self.button(app, "Mark as owned").invoke()
                app.update()
                self.assertFalse(app.model.changes())
                self.assertIsNone(app.pending_autosave)
                self.assertIn("Owned", app.tree.set(row, "location"))
                self.assertTrue(self.button(app, "Delete selected...").instate(["disabled"]))
                app.open_path(path)
                app.filter_var.set("owned")
                app._refresh_tree()
                self.assertEqual(app.tree.get_children(), (row,))
                app.show_task("Saved Items")
                app.tree.selection_set("item|item:8200000001:6")
                app.update()
                self.assertTrue(self.button(app, "Delete selected...").instate(["disabled"]))
                app.show_task("Item Map")
                tree = self.descendant(app.task_frame, "Treeview")
                tree.selection_set("player")
                app.update()
                self.assertTrue(self.button(app, "Mark as owned").instate(["disabled"]))
                tree.selection_set("6")
                app.update()
                self.assertTrue(self.button(app, "Delete selected...").instate(["disabled"]))
                self.assertIn(car["name"], tree.set("6", "location"))
                self.button(app, "Mark as owned").invoke()
                app.update()
                self.assertIn("Owned", tree.set("6", "location"))
                self.descendant(app.task_frame, "TEntry").insert(0, "owned")
                self.assertEqual(tree.get_children(), ("6",))
                with patch("native_gui.messagebox.askyesno", return_value=False) as ask:
                    self.button(app, "Remove owned mark...").invoke()
                    self.assertEqual(ask.call_args.kwargs["default"], "no")
                self.assertTrue(app.model.is_owned("8200000001"))
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Remove owned mark...").invoke()
                app.update()
                self.assertEqual(tree.get_children(), ())
                self.assertFalse(app.model.is_owned("8200000001"))
                self.assertTrue(app.model.is_owned("8000000001"))
                self.assertTrue(self.button(app, "Mark as owned").instate(["disabled"]))
                app.model.stage("item:3000000001:1:Quantity", "6")
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    app.reset_drafts()
                self.assertTrue(app.model.is_owned("8000000001"))
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_cleanup_manual_owned_multi_select_and_safe_bulk_delete(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = save_text().encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "profile", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("World Cleanup")
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                tree = self.descendant(app.task_frame, "Treeview")
                refs = ("3000000001", "6000000001")
                tree.selection_set(refs)
                app.update()
                self.button(app, "Mark as owned").invoke()
                for ref in (*refs, "5000000001"):
                    self.assertIn("Owned", tree.set(ref, "status"))
                    self.assertTrue(tree.set(ref, "status").startswith("Blocked"))
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Delete all shown...").invoke()
                self.assertEqual(app.model.staged_deletes(), {"2000000001"})
                search = self.descendant(app.task_frame, "TEntry")
                search.insert(0, "Owned")
                self.assertEqual(set(tree.get_children()), set(refs))
                search.delete(0, "end")
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo.set("Owned")
                combo.event_generate("<<ComboboxSelected>>")
                self.assertEqual(set(tree.get_children()), set(refs))
                tree.selection_set(refs)
                app.update()
                app.change_font(10)
                app.dark_var.set(True)
                app.set_appearance()
                app.update()
                self.assertEqual(set(tree.selection()), set(refs))
                self.assertTrue(self.button(app, "Remove owned mark...").instate(["!disabled"]))
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Remove owned mark...").invoke()
                self.assertEqual(tree.get_children(), ())
                self.assertIsNone(app.model.delete_planner.reason("3000000001"))
                self.assertTrue(app.model.delete_planner.candidates["5000000001"].overridable)
                self.assertEqual(app.model.staged_deletes(), {"2000000001"})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_failed_owned_mark_cancels_the_pending_delete_before_autosave(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = save_text().encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "profile", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("Saved Items")
                app.tree.selection_set("item|item:3000000001:1")
                app.update()
                app.settings["autosave"] = True
                with patch("native_gui.messagebox.askyesno", return_value=True):
                    self.button(app, "Delete selected...").invoke()
                self.assertIsNotNone(app.pending_autosave)
                with patch("preferences.update_owned", side_effect=OSError("read-only")), \
                        patch("native_gui.messagebox.showerror") as error:
                    self.button(app, "Mark as owned").invoke()
                self.assertIn("read-only", error.call_args.args[1])
                self.assertIn("canceled", error.call_args.args[1])
                self.assertIsNone(app.pending_autosave)
                self.assertFalse(app.model.is_owned("3000000001"))
                self.assertFalse(app.model.changes())
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_protected_confirmation_pauses_and_resumes_pending_autosave(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = save_text().encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("Vehicles")
                app.settings["autosave"] = True
                app.model.stage("item:3000000001:1:Quantity", "7")
                app.schedule_autosave()
                self.assertIsNotNone(app.pending_autosave)
                for confirm in (False, True):
                    def review(title, message, **options):
                        self.assertIsNone(app.pending_autosave)
                        self.assertIn("Autosave is ON", message)
                        self.assertEqual(options["default"], "no")
                        return confirm

                    with patch("native_gui.messagebox.askyesno", side_effect=review):
                        self.assertEqual(app._toggle_deletion("8000000001"), confirm)
                    self.assertIsNotNone(app.pending_autosave)
                    self.assertEqual(app.model.marked_for_deletion("8000000001"), confirm)
                    self.assertEqual(path.read_bytes(), original)
                app.after_cancel(app.pending_autosave)
                app._autosave()
                self.assertFalse(app.model.document.vehicles)
                bandage = json.loads(path.read_bytes())["bandage_1(Clone)8"]["value"]["objs"]
                self.assertEqual(bandage["Quantity"]["value"], 7)
            finally:
                app.destroy()

    def test_map_delete_uses_current_row_and_never_targets_player_or_blocked_items(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            data = json.loads(save_text())
            data["Player"]["value"]["objs"]["Health"] = {"__type": "float", "value": 75}
            path.write_text(json.dumps(data), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings["autosave"] = False
                app.show_task("Item Map")
                tree = self.descendant(app.task_frame, "Treeview")
                button = self.button(app, "Delete selected...")
                self.assertTrue(button.instate(["disabled"]))
                tree.selection_set("player")
                app.update()
                self.assertTrue(button.instate(["disabled"]))
                tree.selection_set("2")
                app.update()
                with patch("native_gui.messagebox.showerror") as error, patch("native_gui.messagebox.askyesno") as ask:
                    button.invoke()
                    self.assertIn("ModLog", error.call_args.args[1])
                    ask.assert_not_called()
                tree.selection_set("1")
                app.update()
                with patch("native_gui.messagebox.askyesno", return_value=True) as ask, \
                        patch("native_gui.messagebox.showerror", side_effect=AssertionError):
                    button.invoke()
                    self.assertIn("bandage_1(Clone)8", ask.call_args.args[1])
                    self.assertEqual(app.model.changes(), {"delete:3000000001": True})
                    self.button(app, "Unmark selected").invoke()
                    self.assertFalse(app.model.changes())
                    button.invoke()
                    self.assertTrue(app.save())
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                self.assertNotIn("bandage_1(Clone)8", [tree.item(r, "text") for r in tree.get_children()])
                self.assertTrue(self.button(app, "Delete selected...").instate(["disabled"]))
            finally:
                app.destroy()

    def test_cleanup_status_filter_ignores_protected_in_a_blocked_reason(self):
        from test_es3_delete import save_text
        data = json.loads(save_text())
        data["WildWasteland.CleanupProtected"] = {"__type": "unrecognized", "value": ["ammo(Clone)11"]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_text(json.dumps(data), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("World Cleanup")
                self.assertEqual(app.model.stage_deletes(["2000000001"]), (1, []))
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                tree = self.descendant(app.task_frame, "Treeview")
                search = self.descendant(app.task_frame, "TEntry")
                for query, status in ((" ProTected ", "Protected"), ("Blocked", "Blocked"), ("can delete", "Can delete"),
                                      ("marked", "Marked"), ("Marked for deletion", "Marked")):
                    search.delete(0, "end")
                    search.insert(0, query)
                    self.assertTrue(tree.get_children())
                    self.assertTrue(all(tree.set(r, "status").startswith(status) for r in tree.get_children()))
                search.delete(0, "end")
                search.insert(0, "CleanupProtected")
                self.assertEqual(set(tree.get_children()), {"5000000001", "6000000001"})
                self.assertIn("box(Clone)10", tree.set("6000000001", "status"))
            finally:
                app.destroy()

    def test_world_cleanup_override_requires_explicit_selection_and_warning(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(save_text().encode("utf-8"))
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings["autosave"] = False
                app.show_task("World Cleanup")
                app.update()
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                self.assertIn("Blocked", tree.set("4000000001", "status"))
                self.assertIn("Protected (select it to override)", tree.set("6000000001", "status"))
                tree.selection_set(("6000000001",))
                with patch("native_gui.messagebox.askyesno", return_value=True) as ask:
                    self.button(app, "Delete all shown...").invoke()
                self.assertNotIn("PROTECTED", " ".join(str(c.args[0]) for c in ask.call_args_list))
                self.assertEqual(app.model.staged_deletes(), {"2000000001", "3000000001"})
                app.model.unstage_deletes(["2000000001", "3000000001"])
                search = self.descendant(app.task_frame, "TEntry")
                search.insert(0, "AMMO")
                app.update()
                self.assertEqual(set(tree.get_children()), {"6000000001"})
                search.delete(0, "end")
                search.insert(0, "protected")
                app.update()
                self.assertNotIn("2000000001", tree.get_children())
                self.assertTrue(tree.bind("<Control-a>"))
                self.assertEqual(app._cleanup_select_all(), "break")
                self.assertEqual(set(tree.selection()), set(tree.get_children()))
                tree.selection_set(("6000000001",))
                search.delete(0, "end")
                app.update()
                self.assertEqual(tree.selection(), ("6000000001",))
                self.assertTrue(tree.heading("#0", "text").endswith("\u25b2"))
                order = list(tree.get_children())
                self.assertEqual(order, sorted(order, key=lambda r: tree.item(r, "text").casefold()))
                tree.heading("#0", "command")
                app.tk.call(tree.heading("#0", "command"))
                self.assertEqual(list(tree.get_children()), order[::-1])
                self.assertTrue(tree.heading("#0", "text").endswith("\u25bc"))
                self.assertEqual(tree.selection(), ("6000000001",))
                app.tk.call(tree.heading("distance", "command"))
                self.assertTrue(tree.heading("distance", "text").endswith("\u25b2"))
                self.assertEqual(tree.heading("#0", "text"), "Object")
                tree.selection_set(("2000000001", "6000000001"))
                with patch("native_gui.messagebox.askyesno", return_value=False) as ask:
                    self.button(app, "Delete selected...").invoke()
                self.assertEqual(ask.call_count, 1)
                self.assertIn("Rat_Dead(Clone)7", ask.call_args.args[1])
                self.assertIn("1 selected row(s) are PROTECTED", ask.call_args.args[1])
                tree.selection_set(("6000000001",))
                with patch("native_gui.messagebox.askyesno", return_value=False) as ask:
                    self.button(app, "Delete selected...").invoke()
                self.assertEqual(ask.call_args.args[0], "Delete PROTECTED objects?")
                self.assertEqual(ask.call_args.kwargs["default"], "no")
                self.assertIn("box(Clone)10 + 1 attached part(s)", ask.call_args.args[1])
                self.assertIn("ammo(Clone)11", ask.call_args.args[1])
                self.assertEqual(app.model.staged_deletes(), set())
                tree.selection_set(("6000000001", "4000000001"))
                with patch("native_gui.messagebox.askyesno", return_value=True), \
                        patch("native_gui.messagebox.showerror", side_effect=AssertionError):
                    self.button(app, "Delete selected...").invoke()
                    self.assertEqual(app.model.staged_deletes(), {"5000000001"})
                    self.assertIn("overridden", tree.set("6000000001", "status"))
                    self.assertTrue(app.save())
                data = json.loads(path.read_text(encoding="utf-8"))
                names = [o["name"] for o in data["newGOArray_Items"]["value"]["array"]]
                self.assertNotIn("box(Clone)10", names)
                self.assertNotIn("ammo(Clone)11", names)
                self.assertIn("akms(Clone)9", names)
            finally:
                app.destroy()

    def test_world_cleanup_marks_previews_and_deletes_only_safe_objects(self):
        from test_es3_delete import save_text
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = save_text().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings["autosave"] = False
                app.show_task("World Cleanup")
                app.update()
                self.assertEqual(str(self.button(app, "Delete selected...").cget("state")), "normal")
                self.assertEqual(self.descendant(app.task_frame, "TSpinbox").get(), "100")
                tree = self.descendant(app.task_frame, "Treeview")
                self.assertEqual(set(tree.get_children()), {"2000000001"})
                tree.selection_set(tree.get_children())
                with patch("native_gui.messagebox.askyesno", return_value=False) as ask:
                    self.button(app, "Delete selected...").invoke()
                self.assertIn("Rat_Dead(Clone)7", ask.call_args.args[1])
                self.assertEqual(app.model.changes(), {})
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("All")
                combo.event_generate("<<ComboboxSelected>>")
                app.update()
                self.assertEqual(set(tree.get_children()), {"2000000001", "3000000001"})
                tree.selection_set("2000000001")
                with patch("native_gui.messagebox.askyesno", return_value=True), \
                        patch("native_gui.messagebox.showerror", side_effect=AssertionError):
                    self.button(app, "Delete selected...").invoke()
                    self.assertEqual(app.model.staged_deletes(), {"2000000001"})
                    self.assertTrue(app.save())
                data = json.loads(path.read_text(encoding="utf-8"))
                names = [o["name"] for o in data["newGOArray_Items"]["value"]["array"]]
                self.assertNotIn("Rat_Dead(Clone)7", names)
                self.assertNotIn("Rat_Dead(Clone)7", data)
                self.assertIn("bandage_1(Clone)8", names)
                self.assertIn("akms(Clone)9", names)
                backups = list(root.glob("SaveGame1.es3.*.bak"))
                self.assertTrue(any(b.read_bytes() == original for b in backups))
            finally:
                app.destroy()

    def test_canceling_zero_retention_preserves_existing_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                backup = app.storage.source.load_backup
                app.limit_var.set("0")
                with patch("native_gui.messagebox.askyesno", return_value=False):
                    app.apply_limit()
                self.assertEqual(app.storage.settings()["backupLimit"], 3)
                self.assertTrue(backup.exists())
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_refusing_to_discard_drafts_does_not_open_or_back_up_another_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            other = root / "SaveGame2.es3"
            original = GAME.encode("utf-8")
            path.write_bytes(original)
            other.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               app.model.stage("Player.Health", "invalid")
               with patch("native_gui.messagebox.askyesno", return_value=False):
                   app.open_path(other)
               self.assertEqual(app.storage.source.path, path)
               self.assertEqual(app.model.drafts["Player.Health"], "invalid")
               self.assertEqual(other.read_bytes(), original)
               self.assertEqual(list(root.glob("SaveGame2.es3.*.original.bak")), [])
            finally:
               app.destroy()

    def test_item_filter_and_selection_preserve_separate_drafts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = fixture().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                self.button(app, "Saved Items").invoke()
                app.tree.selection_set("item|item:r1:0")
                app._selected()
                box = next(child for child in app.detail.winfo_children() if child.winfo_class() == "TFrame")
                entry = next(child for child in box.winfo_children() if child.winfo_class() == "TEntry")
                entry.delete(0, "end")
                entry.insert(0, "12")
                app.filter_var.set("radiator")
                app._refresh_tree()
                app.tree.selection_set("item|item:r4:3")
                app._selected()
                app.model.stage("item:r4:3:Condition", "80")
                app.filter_var.set("")
                app._refresh_tree()
                app.tree.selection_set("item|item:r1:0")
                app._selected()
                self.assertEqual(app.model.changes(), {"item:r1:0:Quantity": 12, "item:r4:3:Condition": 80})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_item_inspector_shows_saved_identity_and_capacity_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = fixture().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                self.button(app, "Saved Items").invoke()
                app.tree.selection_set("item|item:r4:3")
                app._selected()
                labels = "\n".join(child.cget("text") for child in app.detail.winfo_children()
                                   if child.winfo_class() == "TLabel")
                for evidence in ("Reference: r4", "Transform: t3", "Parent: World root",
                                 "Local position: 0.0, 0.0, 0.0", "Prefab: 5669857674379848146",
                                 "Liquid capacity source: verified prefab"):
                    self.assertIn(evidence, labels)
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_editable_only_filter_persists_without_writing_the_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = fixture().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                self.button(app, "Saved Items").invoke()
                app.editable_only.set(True)
                app.set_editable_only()
                self.assertTrue(app.storage.settings()["editableOnly"])
                self.assertFalse(app.tree.exists("item|item:r3:2"))
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()
            restarted = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            restarted.withdraw()
            try:
                restarted.update()
                self.assertTrue(restarted.editable_only.get())
                self.button(restarted, "Saved Items").invoke()
                self.assertFalse(restarted.tree.exists("item|item:r3:2"))
                self.assertEqual(path.read_bytes(), original)
            finally:
                restarted.destroy()

    def test_item_maximize_includes_filtered_items_and_keeps_invalid_drafts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = fixture().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               self.button(app, "Saved Items").invoke()
               app.model.stage("item:r4:3:Condition", "invalid")
               app.filter_var.set("radiator")
               app._refresh_tree()
               self.assertFalse(app.tree.exists("item|item:r1:0"))
               self.button(app, "Maximize All").invoke()
               self.assertEqual(app.model.drafts["item:r1:0:Quantity"], "999")
               self.assertEqual(app.model.drafts["item:r2:1:ammo"], "999")
               self.assertEqual(app.model.drafts["item:r4:3:Condition"], "invalid")
               with patch("native_gui.messagebox.showerror") as error:
                   self.assertFalse(app.save())
               error.assert_called_once()
               self.assertEqual(path.read_bytes(), original)
            finally:
               app.destroy()

    def test_all_vehicle_action_uses_targets_even_with_no_vehicles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = fixture().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.settings = app.storage.update_settings({"targets": {
                    "ammo": 321, "consumables": 456, "nuts": 12345, "liquids": 50,
                }})
                self.button(app, "Vehicles").invoke()
                self.button(app, "Repair & Top Off All").invoke()
                self.assertEqual(app.model.changes()["item:r1:0:Quantity"], 456)
                self.assertEqual(app.model.changes()["item:r2:1:ammo"], 321)
                self.assertNotIn("item:r4:3:Liquid", app.model.changes())
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_ammo_capacity_and_fixed_targets_apply_through_all_bulk_buttons(self):
        extra = (',"ammo_9mm_capacity":{"__type":"int"10}'
                ',"ammo_20gauge_capacity":{"__type":"int"11}'
                ',"ammo_arrow_capacity":{"__type":"int"12}'
                ',"ammo_battery_capacity":{"__type":"int"0}')
        survival = ('\r\n "global":{"__type":"ES3PlayMaker.PMDataWrapper,Assembly-CSharp-firstpass","value":{"objs":{'
                    '"Hunger":{"__type":"float","value":-22},"Fatigue":{"__type":"float","value":-100},'
                    '"Thirst":{"__type":"float","value":5},"Sanity":{"__type":"float","value":-3.5},'
                    '"PlayerHealth":{"__type":"float","value":40}}}},')
        text = (GAME.replace('"ammo_9mm":{"__type":"int"12}', '"ammo_9mm":{"__type":"int"12}' + extra)
                .replace('"armor":{"__type":"float"0}', '"armor":{"__type":"float"124.4989}')
                .replace('\r\n "unknown"', survival + '\r\n "unknown"'))
        original = text.encode("utf-8")
        fixed = {"global.PlayerHealth": 100, "Ammo.armor": 250,
                 "Ammo.ammo_battery_capacity": 100, "global.Hunger": 0, "global.Fatigue": 0, "global.Sanity": 0}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               app.settings = app.storage.update_settings(
                   {"targets": {"ammo": 777, "consumables": 555, "nuts": 12345, "liquids": 50}})
               for task, button in (("Player & Supplies", "Maximize All"),
                                    ("Saved Items", "Maximize All"),
                                    ("Vehicles", "Repair & Top Off All")):
                   with self.subTest(task=task):
                       app.show_task(task)
                       self.button(app, button).invoke()
                       changes = app.model.changes()
                       if task != "Saved Items":
                           for kind in ("22caliber", "9mm", "20gauge", "arrow"):
                               self.assertEqual(changes[f"Ammo.ammo_{kind}_capacity"], 777)
                       self.assertEqual({key: changes[key] for key in fixed}, fixed)
                       self.assertIs(type(changes["Ammo.ammo_battery_capacity"]), int)
                       self.assertNotIn("Player.Health", changes)
                       app.model.drafts.clear()
               app.model.drafts.clear()
               app.model.stage("global.Sanity", "-1")
               app.show_task("Player & Supplies")
               self.button(app, "Maximize All").invoke()
               self.assertEqual(app.model.drafts["global.Sanity"], "-1")
               app.model.drafts.clear()
               self.assertEqual(path.read_bytes(), original)
            finally:
               app.destroy()
        edited = serialize_document(text, fixed)
        for before, after in (('"float"124.4989', '"float"250'), ('"int"0}', '"int"100}'),
                              ('"value":-22', '"value":0'), ('"value":-100', '"value":0'),
                              ('"value":-3.5', '"value":0'), ('"value":40', '"value":100')):
            self.assertIn(after, edited)
            self.assertNotIn(before, edited)
        self.assertIn('"float"1e2', edited)
        self.assertEqual(serialize_document(edited, fixed), edited)

    def test_selected_vehicle_actions_target_only_its_verified_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = synthetic_vehicle_save().encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
               app.update()
               app.settings = app.storage.update_settings(
                  {"targets": {"ammo": 777, "consumables": 555, "nuts": 12345, "liquids": 50}})
               self.button(app, "Vehicles").invoke()
               car = app.model.document.vehicles[0]
               app.tree.selection_set("vehicle|" + car.id)
               app._selected()
               self.button(app, "Repair selected").invoke()
               self.button(app, "Top off selected").invoke()
               changes = app.model.changes()
               self.assertEqual(changes["vehicle:car:0:fuel"], 10)
               self.assertEqual(changes["item:part:0:Condition"], 100)
               self.assertEqual(changes["item:part:0:Liquid"], 3)
               self.assertFalse(any("trailer" in identifier for identifier in changes))
               self.assertEqual(path.read_bytes(), original)
            finally:
               app.destroy()

    def test_map_lists_resolved_and_unresolved_items_without_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            data = json.loads(synthetic_save())
            data["Player"]["value"]["objs"]["Player"]["components"][0]["localPosition"]["x"] = 2
            original = json.dumps(data).encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                self.button(app, "Item Map").invoke()
                tree = self.descendant(app.task_frame, "Treeview")
                rows = {tree.item(item, "text"): tree.set(item, "position") for item in tree.get_children()}
                self.assertEqual(rows["root(Clone)1"], "100.00 / 200.00")
                self.assertEqual(rows["zero(Clone)3"], "100.00 / 198.00")
                self.assertEqual(rows["missing(Clone)4"], "Unresolved")
                self.assertEqual(rows["malformed(Clone)5"], "Unresolved")
                app.tk.call(tree.heading("position", "command"))
                self.assertEqual(tree.get_children()[0], "player")
                self.assertEqual(tree.set(tree.get_children()[-1], "position"), "Unresolved")
                app.tk.call(tree.heading("position", "command"))
                self.assertNotEqual(tree.get_children()[0], "player")
                self.assertEqual(tree.set(tree.get_children()[-1], "position"), "Unresolved")
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_map_marker_and_list_selection_link_to_saved_items(self):
        data = json.loads(synthetic_save())
        items = data["newGOArray_Items"]["value"]["array"]
        items[1]["components"][0]["localPosition"]["x"] = 30
        original = json.dumps(data).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.geometry("1280x720-32000-32000")
            try:
                app.update()
                app.editable_only.set(True)
                app.set_editable_only()
                app.show_task("Item Map")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                canvas = app.map_canvas
                focus = self.button(app, "Zoom to selected object")
                self.assertTrue(focus.instate(["disabled"]))
                coords = canvas.coords("item0")
                canvas.event_generate("<Button-1>", x=int((coords[0] + coords[2]) / 2),
                                      y=int((coords[1] + coords[3]) / 2))
                app.update()
                self.assertEqual(tree.selection(), ("0",))
                self.assertEqual(float(canvas.itemcget("item0", "width")), 3)
                focus.invoke()
                left, top, right, bottom = canvas.coords("item0")
                self.assertEqual((left + right, top + bottom), (canvas.winfo_width(), canvas.winfo_height()))
                self.button(app, "Fit map").invoke()
                tree.selection_set("1")
                app.update()
                self.assertEqual(float(canvas.itemcget("item0", "width")), 1)
                self.assertEqual(float(canvas.itemcget("item1", "width")), 3)
                tree.selection_set("3")
                app.update()
                self.assertTrue(focus.instate(["disabled"]))
                self.assertEqual(float(canvas.itemcget("item1", "width")), 1)
                item_id = app.model.document.items[3].id
                app.status_var.set("Previous map action")
                self.button(app, "Show in Saved Items").invoke()
                app.update()
                self.assertEqual(app.active_task, "Saved Items")
                self.assertEqual(app.status_var.get(), "SaveGame1.es3 is open; no unsaved changes.")
                self.assertEqual(app.tree.selection(), ("item|" + item_id,))
                self.assertEqual(app.tree.parent("item|" + item_id), "")
                self.assertFalse(app.editable_only.get())
                self.assertEqual(app.filter_var.get(), "")
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_map_zoom_centers_preserves_selection_and_fits_after_resize(self):
        data = json.loads(synthetic_save())
        items = data["newGOArray_Items"]["value"]["array"]
        items[0]["components"][0]["localPosition"] = {"x": 20, "y": 0, "z": 20}
        items[1]["components"][0].update(parent=None, localPosition={"x": 12, "y": 0, "z": 20})
        items[2]["components"][0].update(parent=None, localPosition={"x": 14, "y": 0, "z": 20})
        items[3]["components"][0].update(parent=None, localPosition={"x": 100, "y": 0, "z": 20})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(data).encode("utf-8")
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app.show_task("Item Map")
                app.update()
                canvas = app.map_canvas
                tree = self.descendant(app.task_frame, "Treeview")

                def center(tag):
                    left, top, right, bottom = canvas.coords(tag)
                    return ((left + right) / 2, (top + bottom) / 2)

                def spacing():
                    return math.dist(center("item1"), center("item2"))

                def assert_centered(tag):
                    self.assertEqual(center(tag), (canvas.winfo_width() / 2, canvas.winfo_height() / 2))

                full_spacing = spacing()
                search = self.descendant(app.task_frame, "TEntry")
                search.insert(0, "child")
                tree.selection_set("1")
                app.update()
                self.button(app, "Zoom in").invoke()
                assert_centered("item1")
                self.assertAlmostEqual(spacing(), 2 * full_spacing)
                self.button(app, "Zoom out").invoke()
                self.assertAlmostEqual(spacing(), full_spacing)
                canvas.event_generate("<MouseWheel>", delta=120, x=5, y=5)
                assert_centered("item1")
                self.assertAlmostEqual(spacing(), 2 * full_spacing)
                canvas.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
                self.assertAlmostEqual(spacing(), full_spacing)
                canvas.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
                self.assertAlmostEqual(spacing(), full_spacing)
                for _ in range(8):
                    canvas.event_generate("<MouseWheel>", delta=120, x=5, y=5)
                assert_centered("item1")
                self.assertTrue(self.button(app, "Zoom in").instate(["disabled"]))
                self.button(app, "Fit map").invoke()
                self.assertAlmostEqual(spacing(), full_spacing)

                def drag(dx, dy, start=(5, 5)):
                    canvas.event_generate("<ButtonPress-1>", x=start[0], y=start[1])
                    canvas.event_generate("<B1-Motion>", x=start[0] + dx, y=start[1] + dy)
                    canvas.event_generate("<ButtonRelease-1>", x=start[0] + dx, y=start[1] + dy)

                before = center("item1")
                drag(60, 40)
                self.assertEqual(center("item1"), before)
                self.button(app, "Zoom in").invoke()
                assert_centered("item1")
                drag(2, 2)
                assert_centered("item1")
                before = center("item1")
                drag(-60, 0)
                self.assertAlmostEqual(center("item1")[0], before[0] - 60)
                self.assertAlmostEqual(center("item1")[1], before[1])
                self.assertEqual(tree.selection(), ("1",))
                self.assertEqual(canvas.cget("cursor"), "")
                drag(100000, 100000)
                self.assertTrue(self.fully_visible_markers(canvas))
                drag(-100000, -100000)
                self.assertTrue(self.fully_visible_markers(canvas))
                self.button(app, "Fit map").invoke()
                self.assertAlmostEqual(spacing(), full_spacing)
                self.button(app, "Zoom to player").invoke()
                assert_centered("player")
                self.assertAlmostEqual(spacing(), 8 * full_spacing)
                self.assertFalse(canvas.coords("item3"))
                self.assertEqual(tree.get_children(), ("1",))
                self.assertEqual(tree.selection(), ("1",))
                self.assertEqual(float(canvas.itemcget("item1", "width")), 3)
                focus = self.button(app, "Zoom to selected object")
                focus.invoke()
                assert_centered("item1")
                self.assertAlmostEqual(spacing(), 8 * full_spacing)
                self.assertEqual(search.get(), "child")
                self.assertEqual(tree.selection(), ("1",))
                self.button(app, "Zoom in").invoke()
                drag(30, 0)
                focus.invoke()
                assert_centered("item1")
                self.assertAlmostEqual(spacing(), 16 * full_spacing)
                self.button(app, "Zoom to player").invoke()
                app.geometry("1100x680")
                app.dark_var.set(True)
                app.set_appearance()
                app.change_font(20)
                app.update()
                assert_centered("player")
                self.button(app, "Fit map").invoke()
                self.assertTrue(canvas.coords("item3"))
                self.assertEqual(tree.selection(), ("1",))
                search.insert("end", "xxx")
                app.update()
                self.assertTrue(focus.instate(["disabled"]))
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_map_zoom_handles_missing_coincident_and_extreme_positions(self):
        for case in ("missing", "coincident", "extreme"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                data = json.loads(synthetic_save())
                items = data["newGOArray_Items"]["value"]["array"]
                player = data["Player"]["value"]["objs"]["Player"]["components"][0]
                if case == "missing":
                    del player["localPosition"]
                    items.clear()
                else:
                    x = 1.7e308
                    player["localPosition"] = {"x": x, "y": 0, "z": 0}
                    items[:] = items[:1]
                    items[0]["components"][0]["localPosition"] = {
                        "x": -x if case == "extreme" else x, "y": 0, "z": 0,
                    }
                root = Path(directory)
                path = root / "SaveGame1.es3"
                path.write_text(json.dumps(data), encoding="utf-8")
                app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
                app.attributes("-alpha", 0.0)
                try:
                    app.update()
                    app.show_task("Item Map")
                    app.update()
                    canvas = app.map_canvas
                    zoom_in = self.button(app, "Zoom in")
                    focus_player = self.button(app, "Zoom to player")
                    content = canvas.master.master.master
                    summary = next(w.cget("text") for w in content.grid_slaves(row=0))
                    if case == "missing":
                        self.assertIn("Player position unresolved; player zoom unavailable.", summary)
                        self.assertTrue(focus_player.instate(["disabled"]))
                        self.assertTrue(zoom_in.instate(["disabled"]))
                        continue
                    self.assertIn("1 items resolved; 0 unresolved.", summary)
                    self.assertTrue(canvas.coords("item0"))
                    self.assertTrue(canvas.coords("player"))
                    focus_player.invoke()
                    for _ in range(10):
                        zoom_in.invoke()
                    self.assertTrue(zoom_in.instate(["disabled"]))
                    left, top, right, bottom = canvas.coords("player")
                    self.assertEqual((left + right, top + bottom), (canvas.winfo_width(), canvas.winfo_height()))
                    self.assertEqual(bool(canvas.coords("item0")), case == "coincident")
                    self.button(app, "Fit map").invoke()
                    self.assertTrue(canvas.coords("item0"))
                    self.assertTrue(all(math.isfinite(coord) for item in canvas.find_all()
                                        for coord in canvas.coords(item)))
                finally:
                    app.destroy()

    def test_map_remains_scrollable_at_large_text_and_small_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_text(synthetic_save(), encoding="utf-8")
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.attributes("-alpha", 0.0)
            try:
                app.update()
                app._base_font_sizes["TkDefaultFont"] = 16
                app.show_task("Item Map")
                for geometry, text_size in (("1280x720", 100), ("720x480", 80), ("720x480", 140)):
                    with self.subTest(geometry=geometry, text_size=text_size):
                        app.geometry(geometry)
                        app.settings["fontSize"] = text_size
                        app._theme()
                        app.update()
                        app.outer_canvas.yview_moveto(1)
                        app.update()
                        tree = self.descendant(app.task_frame, "Treeview")
                        self.assertLess(app.outer_canvas.yview()[0], app.outer_canvas.yview()[1])
                        self.assertEqual(app.outer_canvas.yview()[1], 1)
                        self.assertGreaterEqual(app.map_canvas.winfo_height(), 300)
                        self.assertTrue(tree.bbox(tree.get_children()[0]))
                        button = self.button(app, "Zoom to player")
                        self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
            finally:
                app.destroy()

    def test_pocket_slots_are_highlighted_searchable_and_protected_across_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            original = json.dumps(pocket_save()).encode()
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("Item Map")
                tree = self.descendant(app.task_frame, "Treeview")
                for row, slot in (("0", 6), ("1", 5), ("2", 4)):
                    self.assertIn("player-owned", tree.item(row, "tags"))
                    self.assertIn(f"slot {slot}", tree.set(row, "location").casefold())
                self.assertFalse(tree.item("3", "tags"))
                self.assertEqual(tree.set("player", "location"), "Player")
                self.descendant(app.task_frame, "TEntry").insert(0, "slot 6")
                self.assertEqual(tree.get_children(), ("0",))
                tree.selection_set("0")
                app.update()
                for task in ("Item Map", "Saved Items"):
                    self.assertEqual(app.active_task, task)
                    self.assertTrue(self.button(app, "Move near player").instate(["disabled"]))
                    self.assertTrue(self.button(app, "Delete selected...").instate(["disabled"]))
                    if task == "Item Map":
                        self.button(app, "Show in Saved Items").invoke()
                        app.update()
                self.assertIn("slot 6", app.tree.set(app.tree.selection()[0], "location").casefold())
                app.show_task("World Cleanup")
                self.descendant(app.task_frame, "TCheckbutton").invoke()
                combo = self.descendant(app.task_frame, "TCombobox")
                combo.set("Items")
                combo.event_generate("<<ComboboxSelected>>")
                self.descendant(app.task_frame, "TEntry").insert(0, "slot 6")
                cleanup = self.descendant(app.task_frame, "Treeview")
                self.assertEqual(cleanup.get_children(), ("a",))
                self.assertTrue(cleanup.set("a", "status").startswith("Blocked:"))
                self.assertEqual(app.model.changes(), {})
                self.assertEqual(path.read_bytes(), original)
            finally:
                app.destroy()

    def test_map_sort_filter_coordinates_and_player_highlights(self):
        data = json.loads(synthetic_save())
        items = data["newGOArray_Items"]["value"]["array"]
        items[0]["components"][0]["parent"] = {"_ES3Ref": "pt"}
        original = json.dumps(data).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "SaveGame1.es3"
            path.write_bytes(original)
            app = EditorGUI(root / "settings.json", root / "legacy", startup_path=path, discover_latest=False)
            app.withdraw()
            try:
                app.update()
                app.show_task("Item Map")
                app.update()
                tree = self.descendant(app.task_frame, "Treeview")
                self.assertIn("player", tree.item("player", "tags"))
                for key in ("0", "1", "2"):
                    self.assertIn("player-owned", tree.item(key, "tags"))
                self.assertFalse(tree.item("3", "tags"))
                app.tk.call(tree.heading("#0", "command"))
                names = [tree.item(key, "text").casefold() for key in tree.get_children()]
                self.assertEqual(names, sorted(names))
                app.tk.call(tree.heading("#0", "command"))
                self.assertEqual([tree.item(key, "text").casefold() for key in tree.get_children()],
                                 list(reversed(names)))
                search = self.descendant(app.task_frame, "TEntry")
                search.insert(0, "player-owned")
                self.assertEqual(set(tree.get_children()), {"0", "1", "2"})
                toggle = self.descendant(app.task_frame, "TCheckbutton")
                toggle.invoke()
                app.update()
                self.assertEqual(tree.get_children(), ())
                toggle.invoke()
                app.update()
                self.assertEqual(set(tree.get_children()), {"0", "1", "2"})
                search.delete(0, "end")
                toggle.invoke()
                app.update()
                self.assertEqual(tree.get_children(), ("player",))
                tree.selection_set("player")
                app.update()
                self.assertIn("disabled", self.button(app, "Show in Saved Items").state())
                for world, label in THEME_LABELS.items():
                    for dark in (False, True):
                        app.theme_var.set(label)
                        app.dark_var.set(dark)
                        app.set_appearance()
                        self.assertEqual(str(tree.tag_configure("player", "background")), app.colors["accent"])
                        self.assertEqual(str(tree.tag_configure("player-owned", "foreground")), app.colors["ink"])
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(app.model.changes(), {})
            finally:
                app.destroy()


if __name__ == "__main__":
    unittest.main()
