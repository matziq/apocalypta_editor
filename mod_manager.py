"""Install, track and remove BepInEx mods for Apocalypter from local zip archives.

The manifest lives in the game's BepInEx folder so tracking stays with the install.
Pre-existing files that a mod replaces are copied to a backup folder first and
restored when that mod is removed.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

APP_ID = "4146760"
GAME_EXE = "Apocalypter.exe"
MANIFEST = "BepInEx/apocalypta_editor_mods.json"
BACKUPS = "BepInEx/apocalypta_editor_backups"
LOADER_MARKER = "BepInEx/core/BepInEx.dll"
MAX_ARCHIVE_BYTES = 1 << 30
ARCHIVE_NAME = re.compile(r"^(?P<name>.+?) (?P<site_id>\d+) (?P<version>\S+) "
                          r"(?P<date>\d{4}-\d\d-\d\dT\d\d-\d\dZ) (?P<file_id>\w+)$")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class ModError(ValueError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _steam_roots() -> list[Path]:
    roots = []
    try:
        import winreg
        for hive, key, value in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                                 (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    roots.append(Path(winreg.QueryValueEx(handle, value)[0]))
            except OSError:
                pass
    except ImportError:
        pass
    return roots


def find_game_dir(steam_roots: list[Path] | None = None) -> Path | None:
    """Locate the Steam install of Apocalypter, or None if it cannot be found."""
    libraries = []
    for root in steam_roots if steam_roots is not None else _steam_roots():
        libraries.append(Path(root))
        try:
            text = (Path(root) / "steamapps" / "libraryfolders.vdf").read_text("utf-8", "replace")
        except OSError:
            continue
        libraries += [Path(match.replace("\\\\", "\\")) for match in re.findall(r'"path"\s+"([^"]+)"', text)]
    for library in dict.fromkeys(libraries):
        try:
            text = (library / "steamapps" / f"appmanifest_{APP_ID}.acf").read_text("utf-8", "replace")
        except OSError:
            continue
        match = re.search(r'"installdir"\s+"([^"]+)"', text)
        if match:
            game = library / "steamapps" / "common" / match.group(1)
            if (game / GAME_EXE).is_file():
                return game
    return None


def game_running() -> bool:
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}", "/NH"], capture_output=True,
                                text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return GAME_EXE.casefold() in result.stdout.casefold()


def _clean_entry(name: str) -> str:
    path = name.replace("\\", "/")
    parts = PurePosixPath(path).parts
    if (not parts or path.startswith("/") or ":" in path
            or any(part in ("", ".", "..") or part.rstrip(" .") != part
                   or part.split(".")[0].casefold() in RESERVED for part in parts)):
        raise ModError(f"Unsafe path in archive: {name!r}")
    return "/".join(parts)


def describe_archive(archive: Path) -> dict:
    """Read an archive without extracting it and work out where every file belongs."""
    archive = Path(archive)
    try:
        bundle = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ModError(f"{archive.name} is not a readable zip archive.") from exc
    with bundle:
        entries, total = [], 0
        for info in bundle.infolist():
            if info.is_dir():
                _clean_entry(info.filename.rstrip("/"))
                continue
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ModError(f"{archive.name} contains a link entry: {info.filename!r}")
            total += info.file_size
            entries.append((_clean_entry(info.filename), info))
    if not entries:
        raise ModError(f"{archive.name} contains no files.")
    if total > MAX_ARCHIVE_BYTES:
        raise ModError(f"{archive.name} expands to more than 1 GiB.")
    names = [name for name, _ in entries]
    loader = LOADER_MARKER in names
    game_root = loader or any(name.split("/")[0].casefold() == "bepinex" for name in names)
    files, skipped = [], []
    for name, info in entries:
        if game_root and not loader and "/" not in name:
            # Documentation at the archive root would otherwise land loose in the game folder.
            skipped.append(name)
            continue
        files.append({"source": info.filename, "path": name if game_root else f"BepInEx/plugins/{name}",
                      "size": info.file_size})
    targets = [entry["path"].casefold() for entry in files]
    if len(set(targets)) != len(targets):
        raise ModError(f"{archive.name} contains the same file more than once.")
    stem = archive.stem
    match = ARCHIVE_NAME.match(stem)
    name, version = (match.group("name"), match.group("version")) if match else (stem, "")
    name = re.sub(rf"\s+[vV]?{re.escape(version)}$", "", name) if version else name
    if loader:
        key = "BepInEx"
    else:
        plugin = [entry["path"].split("/")[2] for entry in files if entry["path"].startswith("BepInEx/plugins/")]
        first = plugin[0] if plugin else PurePosixPath(files[0]["path"]).name
        key = PurePosixPath(first).stem if first.casefold().endswith(".dll") else first
    if not name or name.casefold() in {"beta", "alpha", "release"}:
        name = f"{key[:1].upper()}{key[1:]} ({name.upper()})" if name else key
    return {"key": key, "name": name, "version": version, "archive": archive.name,
            "loader": loader, "files": files, "skipped": skipped}


def load_manifest(game: Path) -> dict:
    path = Path(game) / MANIFEST
    if not path.exists():
        return {"version": 1, "mods": {}}
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("mods"), dict):
        raise ModError(f"Unsupported mod manifest: {path}")
    return data


def _save_manifest(game: Path, manifest: dict) -> None:
    path = Path(game) / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".mods-", suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump(manifest, stream, indent=2)
    os.replace(temporary, path)


def _target(game: Path, relative: str) -> Path:
    root = Path(game).resolve()
    target = (root / relative).resolve()
    if root != target and root not in target.parents:
        raise ModError(f"Path escapes the game folder: {relative}")
    return target


def _owners(manifest: dict, skip: str | None = None) -> dict:
    owners = {}
    for key, record in manifest["mods"].items():
        if key != skip:
            for entry in record["files"]:
                owners.setdefault(entry["path"].casefold(), (key, entry["sha256"]))
    return owners


def plan_install(game: Path, archive: Path) -> dict:
    """Describe an install without changing anything: backups needed and conflicts."""
    game = Path(game)
    info = describe_archive(archive)
    manifest = load_manifest(game)
    owners = _owners(manifest, skip=info["key"])
    previous = {entry["path"].casefold(): entry for entry in
                manifest["mods"].get(info["key"], {}).get("files", [])}
    with zipfile.ZipFile(archive) as bundle:
        for entry in info["files"]:
            digest = hashlib.sha256(bundle.read(entry["source"])).hexdigest()
            entry["sha256"] = digest
            target = _target(game, entry["path"])
            folded = entry["path"].casefold()
            entry["action"] = "new"
            if folded in owners:
                entry["action"] = "shared" if owners[folded][1] == digest else "conflict"
                entry["owner"] = owners[folded][0]
            elif target.exists() and not target.is_file():
                entry["action"] = "conflict"
                entry["owner"] = "a folder"
            elif folded in previous:
                entry["action"] = "upgrade"
            elif target.is_file():
                entry["action"] = "present" if sha256(target) == digest else "backup"
    info["conflicts"] = [entry for entry in info["files"] if entry["action"] == "conflict"]
    info["backups"] = [entry["path"] for entry in info["files"] if entry["action"] == "backup"]
    info["replaces"] = info["key"] in manifest["mods"]
    info["needs_loader"] = not info["loader"] and not (game / LOADER_MARKER).is_file()
    return info


def install(game: Path, archive: Path, now: _dt.datetime | None = None) -> dict:
    """Install an archive into the game folder and record it; rolls back on failure."""
    game = Path(game)
    if not (game / GAME_EXE).is_file():
        raise ModError(f"{game} does not contain {GAME_EXE}.")
    if game_running():
        raise ModError("Close Apocalypter before installing or removing mods.")
    plan = plan_install(game, archive)
    if plan["conflicts"]:
        raise ModError(f'{plan["name"]} conflicts with installed files: ' + ", ".join(
            f'{entry["path"]} ({entry["owner"]})' for entry in plan["conflicts"][:5]))
    manifest = load_manifest(game)
    old = manifest["mods"].get(plan["key"])
    stamp = (now or _dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    backup_root = f"{BACKUPS}/{stamp}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', plan['key'])}"
    undo, records = [], []
    try:
        with zipfile.ZipFile(archive) as bundle:
            for entry in plan["files"]:
                target = _target(game, entry["path"])
                record = {"path": entry["path"], "sha256": entry["sha256"], "size": entry["size"],
                          "backup": None, "preexisting": entry["action"] == "present"}
                if entry["action"] in ("present", "shared"):
                    records.append(record)
                    continue
                inherited = (old and next((item for item in old["files"]
                                           if item["path"].casefold() == entry["path"].casefold()), None))
                if inherited:
                    record["backup"], record["preexisting"] = inherited["backup"], inherited["preexisting"]
                saved = None
                if entry["action"] == "backup":
                    saved = _target(game, f'{backup_root}/{entry["path"]}')
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, saved)
                    if sha256(saved) != sha256(target):
                        raise ModError(f'Backup verification failed for {entry["path"]}.')
                    record["backup"] = saved.relative_to(game.resolve()).as_posix()
                undo.append((target, saved if saved else (target if target.exists() else None),
                             target.read_bytes() if entry["action"] == "upgrade" and target.exists() else None))
                target.parent.mkdir(parents=True, exist_ok=True)
                handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".mod-")
                with os.fdopen(handle, "wb") as stream:
                    stream.write(bundle.read(entry["source"]))
                os.replace(temporary, target)
                if sha256(target) != entry["sha256"]:
                    raise ModError(f'Written file did not verify: {entry["path"]}')
                records.append(record)
        if old:
            kept = {record["path"].casefold() for record in records}
            others = _owners(manifest, skip=plan["key"])
            for entry in old["files"]:
                if entry["path"].casefold() not in kept and entry["path"].casefold() not in others:
                    _remove_file(game, entry)
        manifest["mods"][plan["key"]] = {
            "name": plan["name"], "version": plan["version"], "archive": plan["archive"],
            "archiveSha256": sha256(archive), "installedAt": (now or _dt.datetime.now()).isoformat(timespec="seconds"),
            "loader": plan["loader"], "files": records, "skipped": plan["skipped"]}
        _save_manifest(game, manifest)
    except BaseException:
        for target, saved, content in reversed(undo):
            if content is not None:
                target.write_bytes(content)
            elif saved is not None and saved != target:
                shutil.copy2(saved, target)
            elif saved is None and target.exists():
                target.unlink()
        raise
    return plan


def _remove_file(game: Path, entry: dict) -> str | None:
    """Remove one tracked file, restoring its backup; returns a problem message if kept."""
    target = _target(game, entry["path"])
    if entry.get("preexisting"):
        return None
    problem = None
    if target.is_file():
        if sha256(target) == entry["sha256"]:
            target.unlink()
        else:
            problem = f'{entry["path"]} was changed after install and was left in place.'
    if entry.get("backup") and problem is None:
        saved = _target(game, entry["backup"])
        if saved.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, target)
            if sha256(target) == sha256(saved):
                saved.unlink()
            else:
                problem = f'Restored {entry["path"]} did not verify; its backup was kept.'
        else:
            problem = f'Backup for {entry["path"]} is missing: {entry["backup"]}'
    parent = target.parent
    root = Path(game).resolve()
    while parent != root and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent
    return problem


def uninstall(game: Path, key: str) -> list[str]:
    game = Path(game)
    if game_running():
        raise ModError("Close Apocalypter before installing or removing mods.")
    manifest = load_manifest(game)
    if key not in manifest["mods"]:
        raise ModError(f"{key} is not tracked as installed.")
    others = _owners(manifest, skip=key)
    problems = [problem for entry in manifest["mods"][key]["files"]
                if entry["path"].casefold() not in others
                for problem in [_remove_file(game, entry)] if problem]
    del manifest["mods"][key]
    _save_manifest(game, manifest)
    return problems


def status(game: Path) -> list[dict]:
    """Tracked mods with verified file state, plus untracked BepInEx plugins and patchers."""
    game = Path(game)
    manifest = load_manifest(game)
    loader = (game / LOADER_MARKER).is_file()
    rows, covered = [], set()
    for key, record in sorted(manifest["mods"].items(), key=lambda item: (not item[1]["loader"], item[1]["name"].casefold())):
        missing, changed = [], []
        for entry in record["files"]:
            covered.add(entry["path"].casefold())
            target = game / entry["path"]
            if not target.is_file():
                missing.append(entry["path"])
            elif target.stat().st_size != entry["size"] or sha256(target) != entry["sha256"]:
                changed.append(entry["path"])
        state = ("Missing files" if missing else "Modified" if changed
                 else "Needs BepInEx" if not loader and not record["loader"] else "Installed")
        rows.append({"key": key, "name": record["name"], "version": record["version"], "status": state,
                     "files": len(record["files"]), "installed": record["installedAt"],
                     "archive": record["archive"], "missing": missing, "changed": changed,
                     "backups": [entry["backup"] for entry in record["files"] if entry["backup"]],
                     "tracked": True})
    for folder in ("BepInEx/plugins", "BepInEx/patchers"):
        base = game / folder
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir(), key=lambda item: item.name.casefold()):
            relative = f"{folder}/{child.name}"
            inside = [path for path in ([child] if child.is_file() else child.rglob("*")) if path.is_file()]
            if inside and any(path.relative_to(game).as_posix().casefold() not in covered for path in inside):
                rows.append({"key": relative, "name": child.name, "version": "", "status": "Untracked",
                             "files": len(inside), "installed": "", "archive": "", "missing": [],
                             "changed": [], "backups": [], "tracked": False})
    return rows
