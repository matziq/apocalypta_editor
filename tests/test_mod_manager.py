import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import mod_manager
from mod_manager import ModError


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    return path


class ModManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.game = self.root / "Apocalypter"
        self.game.mkdir()
        (self.game / "Apocalypter.exe").write_bytes(b"exe")
        (self.game / "winhttp.dll").write_bytes(b"other proxy")
        self.loader = make_zip(self.root / "BepInEx v5.4.23.5 Windows x64 (64-bit) 115 5.4.23.5 2026-10-18T08-47Z K8.zip", {
            "winhttp.dll": b"doorstop", "doorstop_config.ini": b"[General]",
            "BepInEx/core/BepInEx.dll": b"core"})
        running = patch("mod_manager.game_running", return_value=False)
        running.start()
        self.addCleanup(running.stop)

    def tearDown(self):
        self.temp.cleanup()

    def test_placement_names_and_root_docs(self):
        folder = make_zip(self.root / "Apocaplayer 30 2.3.9 2026-10-12T11-32Z s0.zip",
                          {"Apocaplayer/Apocaplayer.dll": b"a", "Apocaplayer/data/x.json": b"{}"})
        rooted = make_zip(self.root / "Apocasetter 1 2.0.6 2026-10-03T22-11Z s0.zip",
                          {"README.md": b"doc", "BepInEx/plugins/Apocasetter/A.dll": b"b"})
        beta = make_zip(self.root / "BETA 0.5.1 10 0.5.1 2026-12-05T08-09Z X.zip", {"multiplayer/m.dll": b"m"})
        info = mod_manager.describe_archive(folder)
        self.assertEqual((info["key"], info["name"], info["version"]), ("Apocaplayer", "Apocaplayer", "2.3.9"))
        self.assertEqual(info["files"][0]["path"], "BepInEx/plugins/Apocaplayer/Apocaplayer.dll")
        info = mod_manager.describe_archive(rooted)
        self.assertEqual(info["skipped"], ["README.md"])
        self.assertEqual([entry["path"] for entry in info["files"]], ["BepInEx/plugins/Apocasetter/A.dll"])
        self.assertEqual(mod_manager.describe_archive(beta)["name"], "Multiplayer (BETA)")
        loader = mod_manager.describe_archive(self.loader)
        self.assertTrue(loader["loader"])
        self.assertIn("winhttp.dll", [entry["path"] for entry in loader["files"]])

    def test_unsafe_archives_are_rejected(self):
        for name in ("../evil.dll", "C:/evil.dll", "/abs.dll", "plugins/con.txt", "a/b ./c.dll"):
            bad = make_zip(self.root / "bad.zip", {name: b"x"})
            with self.assertRaises(ModError, msg=name):
                mod_manager.describe_archive(bad)
        self.assertFalse((self.root / "evil.dll").exists())

    def test_install_backs_up_tracks_and_uninstall_restores(self):
        plan = mod_manager.plan_install(self.game, self.loader)
        self.assertEqual(plan["backups"], ["winhttp.dll"])
        mod_manager.install(self.game, self.loader)
        self.assertEqual((self.game / "winhttp.dll").read_bytes(), b"doorstop")
        rows = mod_manager.status(self.game)
        self.assertEqual([(row["key"], row["status"]) for row in rows], [("BepInEx", "Installed")])
        backup = self.game / rows[0]["backups"][0]
        self.assertEqual(backup.read_bytes(), b"other proxy")
        plugin = make_zip(self.root / "Apocapocket 7 2.0.7 2026-10-09T03-22Z m.zip", {"Apocapocket/Apocapocket.dll": b"p"})
        mod_manager.install(self.game, plugin)
        (self.game / "BepInEx/plugins/Apocapocket/Apocapocket.dll").write_bytes(b"edited")
        states = {row["key"]: row["status"] for row in mod_manager.status(self.game)}
        self.assertEqual(states["Apocapocket"], "Modified")
        self.assertEqual(mod_manager.uninstall(self.game, "Apocapocket"),
                         ["BepInEx/plugins/Apocapocket/Apocapocket.dll was changed after install and was left in place."])
        self.assertEqual(mod_manager.uninstall(self.game, "BepInEx"), [])
        self.assertEqual((self.game / "winhttp.dll").read_bytes(), b"other proxy")
        self.assertFalse((self.game / "BepInEx/core").exists())
        self.assertEqual(json.loads((self.game / mod_manager.MANIFEST).read_text())["mods"], {})

    def test_missing_untracked_needs_loader_and_conflicts(self):
        plugin = make_zip(self.root / "QuadBed 139 1 2026-11-25T10-29Z 5.zip", {"QuadBed/QuadBed.dll": b"q"})
        mod_manager.install(self.game, plugin)
        self.assertEqual(mod_manager.status(self.game)[0]["status"], "Needs BepInEx")
        (self.game / "BepInEx/plugins/QuadBed/QuadBed.dll").unlink()
        (self.game / "BepInEx/plugins/Loose.dll").write_bytes(b"l")
        states = {row["name"]: row["status"] for row in mod_manager.status(self.game)}
        self.assertEqual(states, {"QuadBed": "Missing files", "Loose.dll": "Untracked"})
        clash = make_zip(self.root / "Other 1 1.0 2026-11-25T10-29Z 5.zip",
                         {"BepInEx/plugins/Other/x.dll": b"o", "BepInEx/plugins/QuadBed/QuadBed.dll": b"different"})
        mod_manager.install(self.game, make_zip(self.root / "QuadBed 139 1 2026-11-25T10-29Z 5.zip",
                                                {"QuadBed/QuadBed.dll": b"q"}))
        with self.assertRaises(ModError):
            mod_manager.install(self.game, clash)

    def test_failed_install_rolls_back(self):
        plugin = make_zip(self.root / "Two 1 1.0 2026-11-25T10-29Z 5.zip", {"Two/a.dll": b"a", "Two/b.dll": b"b"})
        real = mod_manager._save_manifest
        with patch("mod_manager._save_manifest", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                mod_manager.install(self.game, plugin)
        self.assertFalse((self.game / "BepInEx/plugins/Two/a.dll").exists())
        self.assertIs(mod_manager._save_manifest, real)

    def test_running_game_blocks_changes(self):
        with patch("mod_manager.game_running", return_value=True), self.assertRaises(ModError):
            mod_manager.install(self.game, self.loader)

    def test_find_game_dir_from_steam_library(self):
        steam = self.root / "Steam"
        library = self.root / "Library"
        (steam / "steamapps").mkdir(parents=True)
        (steam / "steamapps/libraryfolders.vdf").write_text(f'"0" {{ "path" "{str(library).replace(chr(92), chr(92) * 2)}" }}')
        (library / "steamapps/common/Apocalypter").mkdir(parents=True)
        (library / "steamapps/common/Apocalypter/Apocalypter.exe").write_bytes(b"")
        (library / "steamapps/appmanifest_4146760.acf").write_text('"installdir" "Apocalypter"')
        self.assertEqual(mod_manager.find_game_dir([steam]), library / "steamapps/common/Apocalypter")
        self.assertIsNone(mod_manager.find_game_dir([self.root / "none"]))

    def test_gui_lists_installs_and_removes(self):
        from native_gui import EditorGUI
        app = EditorGUI(self.root / "settings.json", self.root / "legacy", discover_latest=False)
        app.withdraw()
        try:
            app.mod_game_dir = self.game
            app.show_task("Mod Manager")
            self.assertEqual(app.mod_tree.get_children(), ())
            with patch("native_gui.messagebox.askyesno", return_value=True), \
                    patch("native_gui.messagebox.showerror") as error:
                plugin = make_zip(self.root / "Apocapocket 7 2.0.7 2026-10-09T03-22Z m.zip",
                                  {"Apocapocket/Apocapocket.dll": b"p"})
                app.mod_install([str(plugin), str(self.loader)])
                error.assert_not_called()
                names = [app.mod_tree.item(item, "text") for item in app.mod_tree.get_children()]
                self.assertEqual(names[0], "BepInEx v5.4.23.5 Windows x64 (64-bit)")
                self.assertIn("Apocapocket", names)
                pocket = app.mod_tree.get_children()[names.index("Apocapocket")]
                self.assertEqual(app.mod_tree.set(pocket, "status"), "Installed")
                app.mod_tree.focus(pocket)
                remove = next(button for frame in app.mod_tree.master.winfo_children()
                              for button in frame.winfo_children()
                              if button.winfo_class() == "TButton" and button.cget("text") == "Remove selected")
                remove.invoke()
                self.assertNotIn("Apocapocket", [app.mod_tree.item(item, "text") for item in app.mod_tree.get_children()])
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
