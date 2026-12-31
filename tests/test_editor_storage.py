import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from editor_storage import EditorStorage
from storage_primitives import list_backups

SAVE = b'{"FOV":{"__type":"float","value":60}}'


class EditorStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.path = root / "SaveGame1.es3"
        self.path.write_bytes(SAVE)
        self.settings = root / "editor_settings.json"

    def test_external_policy_change_blocks_stale_editor(self):
        first = EditorStorage(self.settings)
        second = EditorStorage(self.settings)
        first.open(self.path)
        second.open(self.path)
        first.apply_backup_limit(0)
        with self.assertRaisesRegex(OSError, "policy changed"):
            second.save({"FOV": 70}, confirmed=True)
        self.assertEqual(self.path.read_bytes(), SAVE)

    def test_failed_settings_write_does_not_prune_or_change_policy(self):
        editor = EditorStorage(self.settings)
        source = editor.open(self.path)
        backup = source.load_backup
        with patch("preferences.save", side_effect=OSError("cannot write settings")):
            with self.assertRaisesRegex(OSError, "settings"):
                editor.apply_backup_limit(0)
        self.assertEqual(source.backup_limit, 3)
        self.assertTrue(backup.exists())
        self.assertEqual(len(list_backups(self.path)), 1)

    def test_pruning_refuses_externally_changed_source(self):
        editor = EditorStorage(self.settings)
        editor.open(self.path)
        self.path.write_bytes(SAVE.replace(b"60", b"61"))
        with self.assertRaisesRegex(OSError, "changed outside"):
            editor.prune_now()
        self.assertEqual(len(list_backups(self.path)), 1)

    def test_owned_marks_follow_rotating_saves_and_stop_stale_or_overridden_writes(self):
        from editor_model import EditorModel
        from test_es3_delete import save_text
        data = json.loads(save_text())
        data["Player"]["value"]["objs"]["Health"] = {"__type": "float", "value": 75}
        original = json.dumps(data).encode()
        self.path.write_bytes(original)
        other_path = self.path.with_name("WW_auto-" + "a" * 32 + ".es3")
        other_path.write_bytes(original)
        profile = self.path.parent / "profile"
        first = EditorStorage(self.settings, profile)
        second = EditorStorage(self.path.parent / "standalone.json", profile)
        opened = first.open(self.path)
        second.open(other_path)
        keys = EditorModel.from_source(opened).ownership_keys(["3000000001"])
        first.update_owned(keys, True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.settings.exists())
        deletion = {"delete:3000000001": "override"}
        with self.assertRaisesRegex(OSError, "Owned"):
            second.save(deletion, confirmed=True, autosave=True)
        export = self.path.with_name("export.es3")
        with self.assertRaisesRegex(OSError, "Owned"):
            second.export_copy(export, deletion)
        model = EditorModel.from_source(second.open(other_path))
        self.assertTrue(model.is_owned("3000000001"))
        self.assertEqual(model.stage_deletes(["3000000001"], override=True)[0], 0)
        with self.assertRaisesRegex(ValueError, "Owned"):
            second.save(deletion, confirmed=True)
        with self.assertRaisesRegex(ValueError, "Owned"):
            second.export_copy(export, deletion)
        self.assertFalse(export.exists())
        self.assertEqual(other_path.read_bytes(), original)
        second.save({"item:3000000001:1:Quantity": 8}, confirmed=True)
        self.assertTrue(EditorModel.from_source(second.source).is_owned("3000000001"))
        first.update_owned(keys, False)
        self.assertFalse(EditorModel.from_source(second.open(other_path)).is_owned("3000000001"))
        self.assertTrue(second.save(deletion, confirmed=True)["saved"])
        self.assertNotIn(b"bandage_1(Clone)8", other_path.read_bytes())

    def test_independent_owned_marks_merge_without_unlocking_the_rest_of_the_group(self):
        from editor_model import EditorModel
        from test_es3_delete import save_text
        self.path.write_bytes(save_text().encode())
        first = EditorStorage(self.settings)
        second = EditorStorage(self.settings)
        model = EditorModel.from_source(first.open(self.path))
        second.open(self.path)
        box = model.ownership_keys(["5000000001"])
        contents = model.ownership_keys(["6000000001"])
        first.update_owned(box, True)
        self.assertEqual(second.update_owned(contents, True), box | contents)
        model.set_owned(first.update_owned(box, False))
        self.assertFalse(model.is_owned("5000000001"))
        self.assertEqual(model.deletion_lock("5000000001"), "ammo(Clone)11")
        self.assertEqual(model.stage_deletes(["5000000001"], override=True)[0], 0)
        self.assertEqual(second.open(self.path).owned, contents)

    def test_unreadable_or_unwritable_owned_marks_never_silently_unlock_a_save(self):
        from test_es3_delete import save_text
        original = save_text().encode()
        self.path.write_bytes(original)
        editor = EditorStorage(self.settings)
        source = editor.open(self.path)
        keys = frozenset({("3000000001", "bandage_1(Clone)8")})
        editor.update_owned(keys, True)
        before = editor.owned_path.read_bytes()
        with patch("preferences.replace_file", side_effect=OSError("locked")):
            with self.assertRaisesRegex(OSError, "locked"):
                editor.update_owned(keys, False)
        self.assertEqual(source.owned, keys)
        self.assertEqual(editor.owned_path.read_bytes(), before)
        for bad in (b'{"version":1,"objects":[[]]}', b'{"version":true,"objects":[]}',
                    b'{"version":1,"objects":[],"objects":[]}', b'{"version":1,"objects":[["r","x"],["r","x"]]}'):
            editor.owned_path.write_bytes(bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Owned"):
                editor.save({"delete:3000000001": "override"}, confirmed=True)
            with self.assertRaisesRegex(ValueError, "Owned"):
                editor.update_owned(keys, False)
            self.assertEqual(editor.owned_path.read_bytes(), bad)
        editor.owned_path.unlink()
        with self.assertRaisesRegex(OSError, "missing"):
            editor.update_owned(keys, False)
        self.assertEqual(source.owned, keys)
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
