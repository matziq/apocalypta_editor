"""Transfer only the newest numbered ES3 slot and the shared menu/settings file."""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from es3_parser import decode_save_text, parse
from storage_primitives import create_verified_backup, digest, read_bounded
from windows_file_safety import fingerprint, hold_unchanged, policy_lock, replace_file

ONEDRIVE_SAVES = Path(r"D:\OneDrive\Documents\My Games\Apocalypta")
SAVE_NAME = re.compile(r"(SaveGame[0-9]+|SaveSettings)\.es3", re.IGNORECASE)


def require_game_closed() -> None:
    result = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
        check=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    rows = list(csv.reader(io.StringIO(result.stdout)))
    if not rows or any(len(row) < 5 for row in rows):
        raise OSError("Could not verify running processes. Close the game and retry.")
    if any(row[0].casefold() in {"apocalypter.exe", "apocalypta.exe"} for row in rows):
        raise OSError("Close Apocalypter before transferring saves.")


def _safe_folder(folder: Path) -> None:
    for path in (folder, *folder.parents):
        if path.is_symlink() or path.is_junction():
            raise OSError(f"Save transfer folders must not contain links or junctions: {path}")
        if path.exists() and not path.is_dir():
            raise OSError(f"Not a save folder: {path}")


@dataclass(frozen=True)
class SaveFile:
    name: str
    content: bytes
    identity: tuple
    mtime_ns: int


@dataclass(frozen=True)
class Transfer:
    source: Path
    destination: Path
    files: tuple[SaveFile, ...]
    existing: tuple[SaveFile, ...]
    export: bool = False

    @property
    def backup(self) -> bool:
        return not self.export


def _snapshot(folder: Path, *, complete: bool,
              names: frozenset[str] | None = None) -> tuple[SaveFile, ...]:
    _safe_folder(folder)
    if not folder.exists():
        if complete:
            raise ValueError(f"Save folder not found: {folder}")
        return ()
    files = []
    for path in sorted(folder.iterdir()):
        if not SAVE_NAME.fullmatch(path.name) or (
                names is not None and path.name.casefold() not in names):
            continue
        identity = fingerprint(path)
        if identity is None:
            raise OSError(f"Not a regular single-link save: {path}")
        with hold_unchanged(path, identity):
            content = read_bounded(path)
            parse(decode_save_text(content, path.name))
            files.append(SaveFile(path.name, content, identity, path.stat().st_mtime_ns))
    if complete and (not any(f.name.casefold() == "savesettings.es3" for f in files)
                     or not any(f.name.casefold().startswith("savegame") for f in files)):
        raise ValueError("A complete transfer requires SaveSettings.es3 and at least one SaveGameN.es3.")
    return tuple(files)


def _latest_set(folder: Path) -> tuple[SaveFile, ...]:
    """Return the newest slot (as Load newest picks it) followed by SaveSettings.es3."""
    files = _snapshot(folder, complete=True)
    slots = sorted((f for f in files if f.name.casefold() != "savesettings.es3"),
                   key=lambda f: f.name)
    slots.sort(key=lambda f: f.mtime_ns, reverse=True)
    return (slots[0], *(f for f in files if f.name.casefold() == "savesettings.es3"))


def _names(files: tuple[SaveFile, ...]) -> frozenset[str]:
    return frozenset(f.name.casefold() for f in files)


def _newest_other_slot_ns(folder: Path, exclude: str) -> int:
    newest = 0
    for path in folder.iterdir():
        if (SAVE_NAME.fullmatch(path.name) and path.name.casefold() != exclude
                and path.name.casefold() != "savesettings.es3" and path.is_file()):
            newest = max(newest, path.stat().st_mtime_ns)
    return newest


def prepare_transfer(source: Path, destination: Path, *, export: bool = False) -> Transfer:
    """Plan copying the newest slot and settings. Exports write no backup files to
    the shared OneDrive folder and keep the exported slot newest there."""
    require_game_closed()
    source, destination = source.absolute(), destination.absolute()
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination save folders must be separate.")
    files = _latest_set(source)
    return Transfer(source, destination, files,
                    _snapshot(destination, complete=False, names=_names(files)), export)


def transfer_saves(plan: Transfer, *, confirmed: bool) -> int:
    if not confirmed:
        return 0
    completed = []
    temporary_files = []
    backups = []
    try:
        with policy_lock(plan.destination / ".apocalypter-transfer"), ExitStack() as protection:
            require_game_closed()
            if (_latest_set(plan.source) != plan.files
                    or _snapshot(plan.destination, complete=False,
                                 names=_names(plan.files)) != plan.existing):
                raise OSError("Saves changed after confirmation. Review a new transfer before retrying.")
            for entry in plan.files:
                protection.enter_context(hold_unchanged(plan.source / entry.name, entry.identity))
            plan.destination.mkdir(parents=True, exist_ok=True)
            existing = {entry.name.casefold(): entry for entry in plan.existing}
            for entry in plan.files:
                previous = existing.get(entry.name.casefold())
                if previous is not None and plan.backup:
                    path = plan.destination / previous.name
                    with hold_unchanged(path, previous.identity):
                        backup = create_verified_backup(path, previous.content)
                    backups.append(backup)
                    protection.enter_context(hold_unchanged(backup, fingerprint(backup)))
                    if digest(read_bounded(backup)) != digest(previous.content):
                        raise OSError(f"Recovery backup changed: {backup}")
            # Older slots left by earlier exports are kept, so an export must stay the
            # newest slot there; otherwise a later import could pick a stale slot.
            slot = plan.files[0]
            slot_mtime = slot.mtime_ns
            if plan.export:
                newest_other = _newest_other_slot_ns(plan.destination, slot.name.casefold())
                if slot_mtime <= newest_other:
                    # Two seconds survives FAT and NTFS timestamp rounding.
                    slot_mtime = newest_other + 2_000_000_000
            staged = []
            for entry in plan.files:
                temporary = plan.destination / f".apocalypter-{uuid.uuid4().hex}.tmp"
                with temporary.open("xb") as stream:
                    temporary_files.append(temporary)
                    stream.write(entry.content)
                    stream.flush()
                    os.fsync(stream.fileno())
                mtime = slot_mtime if entry is slot else entry.mtime_ns
                os.utime(temporary, ns=(mtime, mtime))
                if read_bounded(temporary) != entry.content:
                    raise OSError(f"Staged copy verification failed: {entry.name}")
                staged.append((entry, temporary))
            # Slots first, menu metadata last. Never delete destination-only slots.
            staged.sort(key=lambda pair: pair[0].name.casefold() == "savesettings.es3")
            for entry, temporary in staged:
                require_game_closed()
                _safe_folder(plan.destination)
                previous = existing.get(entry.name.casefold())
                target = plan.destination / (previous.name if previous else entry.name)
                if previous:
                    if (fingerprint(target) != previous.identity
                            or read_bounded(target) != previous.content):
                        raise OSError(f"Destination changed: {target}")
                    replace_file(temporary, target)
                else:
                    os.rename(temporary, target)  # Windows refuses an existing destination.
                completed.append(entry.name)
                if read_bounded(target) != entry.content:
                    raise OSError(f"Destination verification failed: {target}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise OSError(
            f"Transfer failed. Replaced/copied {len(completed)} of {len(plan.files)} files"
            f" ({', '.join(completed) or 'none'}). Do not load a partial save set. "
            f"Verified backups retained: {', '.join(map(str, backups)) or 'none'}. {exc}"
        ) from exc
    finally:
        for temporary in temporary_files:
            if temporary.exists():
                temporary.unlink()
    return len(completed)
