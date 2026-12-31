"""Coordinated native save and backup-policy operations."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import preferences
from es3_delete import DELETE_PREFIX
from es3_document import serialize_document
from es3_world import OwnedKeys
from native_storage import (
    Source, _retain, apply_prepared_limit, open_source, prepare_backup_limit, save_source,
)
from storage_primitives import digest, read_bounded
from windows_file_safety import policy_lock


class EditorStorage:
    def __init__(self, settings_path: Path, legacy_dir: Path | None = None):
        self.settings_path = settings_path
        self.legacy_dir = legacy_dir
        self.owned_path = (legacy_dir or settings_path.parent) / "owned_objects.json"
        self.source: Source | None = None

    def settings(self) -> dict:
        return preferences.load(self.settings_path, self.legacy_dir)

    def update_settings(self, updates: dict) -> dict:
        if "backupLimit" in updates:
            raise ValueError("Use the backup-policy operation to change retention.")
        with policy_lock(self.settings_path):
            settings = preferences.validate({**self.settings(), **updates})
            preferences.save(self.settings_path, settings)
            return settings

    def open(self, path: Path) -> Source:
        with policy_lock(self.settings_path):
            settings = self.settings()
            opened = open_source(path, settings["backupLimit"])
            if opened.document.items or opened.document.vehicles:
                opened.owned = preferences.load_owned(self.owned_path)
            self.source = opened
            return opened

    def update_owned(self, keys: OwnedKeys, mark: bool) -> OwnedKeys:
        if self.source is None:
            raise ValueError("Open a save before changing Owned marks.")
        self.source.owned = preferences.update_owned(self.owned_path, keys, mark, required=bool(self.source.owned))
        return self.source.owned

    @contextmanager
    def _checked_source(self, changes: dict):
        """Keep the shared ownership policy stable through the final save or export."""
        if self.source is None:
            raise ValueError("Open a save before saving or exporting.")
        if not any(key.startswith(DELETE_PREFIX) for key in changes):
            yield self.source
            return
        with policy_lock(self.owned_path):
            if preferences.load_owned(self.owned_path) != self.source.owned:
                raise OSError("Owned marks changed in another editor. Reopen the save and review deletions.")
            yield self.source

    def apply_backup_limit(self, limit: int) -> str:
        with policy_lock(self.settings_path):
            settings = self.settings()
            candidate = {**settings, "backupLimit": limit}
            checked = preferences.validate(candidate)
            prepared = prepare_backup_limit(self.source, limit) if self.source is not None else None
            preferences.save(self.settings_path, checked)
            if self.source is not None:
                apply_prepared_limit(self.source, prepared)
                return self.source.retention_warning
            return ""

    def prune_now(self) -> str:
        if self.source is None:
            raise ValueError("Open a save before pruning backups.")
        with policy_lock(self.settings_path):
            current = self.settings()["backupLimit"]
            if current != self.source.backup_limit:
                raise OSError("Backup policy changed in another editor. Apply the current limit first.")
            if digest(read_bounded(self.source.path)) != self.source.hash:
                raise OSError("The original changed outside the editor. Backups were not pruned.")
            self.source.retention_warning = _retain(self.source)
            return self.source.retention_warning

    def save(self, changes: dict, *, confirmed: bool, autosave: bool = False) -> dict:
        if not confirmed:
            return {"canceled": True}
        with policy_lock(self.settings_path):
            current = self.settings()["backupLimit"]
            with self._checked_source(changes) as source:
                return save_source(source, changes, confirmed=True, autosave=autosave, backup_limit=current)

    def export_copy(self, target: Path, changes: dict | None) -> None:
        with self._checked_source(changes or {}) as source:
            content = source.content
            if changes is not None:
                content = serialize_document(content.decode("utf-8"), changes, source.document,
                                             owned=source.owned).encode("utf-8")
            with target.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
