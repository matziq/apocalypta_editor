import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from save_transfer import prepare_transfer, require_game_closed, transfer_saves
from storage_primitives import list_backups
from test_native_storage import SAVE, SLOT_SETTINGS
from windows_file_safety import replace_file


OLDER, NEWER = 1700000000000000000, 1800000000000000000


class SaveTransferTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "source"
        self.destination = self.root / "destination"
        self.source.mkdir()
        (self.source / "SaveGame1.es3").write_bytes(SAVE)
        (self.source / "SaveGame10.es3").write_bytes(SAVE + b" ")
        (self.source / "SaveSettings.es3").write_bytes(SLOT_SETTINGS)
        os.utime(self.source / "SaveGame1.es3", ns=(OLDER, OLDER))
        os.utime(self.source / "SaveGame10.es3", ns=(NEWER, NEWER))
        self.guard = patch("save_transfer.require_game_closed")
        self.closed = self.guard.start()
        self.addCleanup(self.guard.stop)

    def test_roundtrip_newest_slot_and_settings_only_excludes_artifacts(self):
        for name in ("SaveGame1.es3.old.bak", "export.es3", "editor_settings.json", "Player.log"):
            (self.source / name).write_bytes(b"not a save")
        nested = self.source / "backups"
        nested.mkdir()
        (nested / "SaveGame2.es3").write_bytes(SAVE)
        plan = prepare_transfer(self.source, self.destination, export=True)
        self.assertEqual(transfer_saves(plan, confirmed=True), 2)
        self.assertEqual({p.name for p in self.destination.iterdir()},
                         {"SaveGame10.es3", "SaveSettings.es3"})
        for entry in plan.files:
            copied = self.destination / entry.name
            self.assertEqual(copied.read_bytes(), entry.content)
            self.assertEqual(copied.stat().st_mtime_ns, entry.mtime_ns)
        other_computer = self.root / "other-computer"
        self.assertEqual(transfer_saves(prepare_transfer(self.destination, other_computer),
                                       confirmed=True), 2)
        self.assertEqual((other_computer / "SaveSettings.es3").read_bytes(), SLOT_SETTINGS)

    def test_import_overwrites_have_verified_backups_and_extra_slots_are_untouched(self):
        self.destination.mkdir()
        for name in ("SaveGame10.es3", "SaveSettings.es3", "SaveGame99.es3"):
            (self.destination / name).write_bytes(SAVE + b"\n")
        plan = prepare_transfer(self.source, self.destination)
        self.assertEqual(transfer_saves(plan, confirmed=True), 2)
        for name in ("SaveGame10.es3", "SaveSettings.es3"):
            backups = list_backups(self.destination / name)
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0][0].read_bytes(), SAVE + b"\n")
        self.assertEqual((self.destination / "SaveGame99.es3").read_bytes(), SAVE + b"\n")

    def test_export_overwrite_creates_no_backups_and_ignores_stale_files(self):
        self.destination.mkdir()
        for name in ("SaveGame10.es3", "SaveSettings.es3", "SaveGame3.es3"):
            (self.destination / name).write_bytes(SAVE + b"\n")
        (self.destination / "SaveGame3.es3.old.bak").write_bytes(b"stale")
        plan = prepare_transfer(self.source, self.destination, export=True)
        self.assertEqual(transfer_saves(plan, confirmed=True), 2)
        self.assertEqual({p.name for p in self.destination.iterdir()},
                         {"SaveGame10.es3", "SaveSettings.es3", "SaveGame3.es3",
                          "SaveGame3.es3.old.bak"})
        self.assertEqual((self.destination / "SaveGame10.es3").read_bytes(), SAVE + b" ")
        self.assertEqual((self.destination / "SaveGame3.es3").read_bytes(), SAVE + b"\n")

    def test_export_stays_newest_over_stale_newer_cloud_slot(self):
        self.destination.mkdir()
        stale = self.destination / "SaveGame5.es3"
        stale.write_bytes(SAVE + b"\n")
        os.utime(stale, ns=(NEWER + 10**9, NEWER + 10**9))
        self.assertEqual(transfer_saves(prepare_transfer(self.source, self.destination,
                                                         export=True), confirmed=True), 2)
        self.assertEqual(stale.read_bytes(), SAVE + b"\n")
        self.assertEqual((self.destination / "SaveGame10.es3").stat().st_mtime_ns, NEWER + 3 * 10**9)
        imported = prepare_transfer(self.destination, self.root / "other-computer")
        self.assertEqual(imported.files[0].name, "SaveGame10.es3")

    def test_newest_slot_matches_load_newest_tie_break(self):
        os.utime(self.source / "SaveGame10.es3", ns=(OLDER, OLDER))
        plan = prepare_transfer(self.source, self.destination)
        self.assertEqual([f.name for f in plan.files], ["SaveGame1.es3", "SaveSettings.es3"])

    def test_cancel_does_not_create_destination(self):
        plan = prepare_transfer(self.source, self.destination)
        self.assertEqual(transfer_saves(plan, confirmed=False), 0)
        self.assertFalse(self.destination.exists())

    def test_zero_filled_settings_blocks_transfer_before_writing(self):
        settings = self.source / "SaveSettings.es3"
        settings.write_bytes(bytes(len(SLOT_SETTINGS)))
        with self.assertRaisesRegex(ValueError, r"SaveSettings\.es3 contains only zero bytes"):
            prepare_transfer(self.source, self.destination, export=True)
        self.assertFalse(self.destination.exists())

    def test_changed_source_or_destination_is_rejected(self):
        for change_source in (True, False):
            with self.subTest(change_source=change_source):
                plan = prepare_transfer(self.source, self.destination)
                changed = ((self.source / "SaveGame10.es3") if change_source
                           else (self.destination / "SaveGame10.es3"))
                changed.parent.mkdir(exist_ok=True)
                changed.write_bytes(SAVE + b"  ")
                with self.assertRaisesRegex(OSError, "0 of 2.*Saves changed"):
                    transfer_saves(plan, confirmed=True)
                self.assertFalse((self.destination / "SaveSettings.es3").exists())

    def test_incomplete_or_invalid_set_and_unsafe_file_are_rejected(self):
        settings = self.source / "SaveSettings.es3"
        settings.unlink()
        with self.assertRaisesRegex(ValueError, "complete transfer"):
            prepare_transfer(self.source, self.destination)
        settings.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            prepare_transfer(self.source, self.destination)
        settings.write_bytes(SLOT_SETTINGS)
        os.link(settings, self.root / "linked.es3")
        with self.assertRaisesRegex(OSError, "single-link"):
            prepare_transfer(self.source, self.destination)
        with self.assertRaisesRegex(ValueError, "separate"):
            prepare_transfer(self.source, self.source / "nested")

    def test_backup_failure_prevents_all_replacements(self):
        self.destination.mkdir()
        path = self.destination / "SaveGame10.es3"
        path.write_bytes(SAVE + b"\n")
        plan = prepare_transfer(self.source, self.destination)
        with patch("save_transfer.create_verified_backup", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "0 of 2.*disk full"):
                transfer_saves(plan, confirmed=True)
        self.assertEqual(path.read_bytes(), SAVE + b"\n")
        self.assertFalse((self.destination / "SaveSettings.es3").exists())

    def test_partial_failure_is_explicit_and_retains_backups_and_no_temps(self):
        self.destination.mkdir()
        for entry in self.source.iterdir():
            (self.destination / entry.name).write_bytes(SAVE + b"\n")
        plan = prepare_transfer(self.source, self.destination)
        calls = 0

        def fail_second(temporary, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected replacement failure")
            replace_file(temporary, destination)

        with patch("save_transfer.replace_file", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "1 of 2.*Do not load a partial save set"):
                transfer_saves(plan, confirmed=True)
        self.assertEqual(len(list_backups(self.destination / "SaveSettings.es3")), 1)
        self.assertEqual((self.destination / "SaveSettings.es3").read_bytes(), SAVE + b"\n")
        self.assertFalse(list(self.destination.glob("*.tmp")))

    def test_game_starting_after_confirmation_prevents_write(self):
        plan = prepare_transfer(self.source, self.destination)
        self.closed.side_effect = OSError("Close Apocalypter")
        with self.assertRaisesRegex(OSError, "0 of 2.*Close Apocalypter"):
            transfer_saves(plan, confirmed=True)
        self.assertFalse(self.destination.exists())

    def test_process_guard_detects_game_and_fails_closed(self):
        # Exercise the actual guard rather than the transfer-level mock.
        with patch("save_transfer.subprocess.run") as run:
            run.return_value.stdout = '"Apocalypter.exe","123","Console","1","123 K"\n'
            with self.assertRaisesRegex(OSError, "Close Apocalypter"):
                require_game_closed()
            run.return_value.stdout = ""
            with self.assertRaisesRegex(OSError, "Could not verify"):
                require_game_closed()
            run.side_effect = subprocess.CalledProcessError(1, "tasklist")
            with self.assertRaises(subprocess.CalledProcessError):
                require_game_closed()
