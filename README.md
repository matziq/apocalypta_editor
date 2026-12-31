# Apocalypter Save Editor

A native Windows editor for Apocalypter's text-based Easy Save 3 / ES3PlayMaker saves. It edits only verified existing values and preserves unrelated save data.

## Quick start (standalone)

1. Close Apocalypter, download `ApocalypterSaveEditor.zip` from the v2.0.6 or later GitHub release, and extract the whole `ApocalypterSaveEditor` folder. No Python or browser is needed.
2. Start `ApocalypterSaveEditor.exe` inside that folder; keep it with its `_internal` folder. It opens the newest world save, either a numbered `SaveGameN.es3` or a Wild Wasteland `WW_save-`/`WW_auto-`/`WW_live-<32-character id>.es3`, in `%USERPROFILE%\AppData\LocalLow\SawyerK Games\Apocalypter`. **Browse...** starts in that same folder when it exists; use it to choose a slot or `SaveSettings.es3`. Autoload excludes settings, backups, and exported copies.
3. Choose a task, select a row, and edit its supported values. Hover over controls or rows for help; use **Quick start help** for a short walkthrough.
4. Choose **Save changes**, check the displayed destination, and confirm the overwrite. Alternatively, explicitly enable **Autosave on change** or use **More actions** to review, reset, or export drafts. Exports require a new filename and never replace an existing file.

Keep the game closed while editing. Verify the result in the game after making your own independent backup. The editor does not launch or modify the game.

When you save or autosave a numbered slot, the editor also updates its Load-menu date in the sibling `SaveSettings.es3` using the slot's local modification time. The editor backs up the settings file under the same retention limit before changing the date, unless backups are disabled. If the file or date field is missing or unsupported, the slot still saves and the status bar reports that the menu date could not be updated. Exports do not change the date.

The exe is unsigned, so Windows SmartScreen may warn. Choose **More info**, then **Run anyway**, or run from source with `run.bat`.

Since v2.0.6 the standalone build is one folder rather than a single exe. The v2.0.5
single-file exe extracted `python312.dll` under `%TEMP%`, where Windows Enterprise Code
Integrity blocked it (event 3077) on the build machine; the one-folder build loads its
DLLs from beside the exe and passed its launch smoke test there. Do not disable
security policy; if your policy still blocks it, use `run.bat`.

## OneDrive save transfer

**Export Saves to OneDrive** copies the newest save from the opened save's folder
(or this computer's discovered LocalLow save folder) to
`D:\OneDrive\Documents\My Games\Apocalypta`. **Import Saves from OneDrive** copies
the newest save in that folder back to the local folder on the other computer. If no
local folder exists, choose the intended game save folder. You can import before
opening a save.

Each transfer copies exactly two files: the newest numbered `SaveGameN.es3` slot
(chosen like **Load newest**: latest modification time, then name order) and
`SaveSettings.es3`, which contains shared settings and Load-menu dates and is
required alongside the slot. Both must be present. File names and bytes are
preserved; modification times are too, except as noted below for exports. Older slots, backups (`.bak`), exported copies,
logs, and editor files are never copied.

Close the game on **both** computers, save or reset drafts, and finish OneDrive sync
before importing. Transfers detect a locally running Apocalypter and fail closed
if process inspection fails. Each operation confirms the slot, source, destination,
and overwrite count. **Export** writes no backup files to OneDrive; overwritten
OneDrive copies are replaced atomically after a change check (your local saves are
the originals). **Import** gives every overwritten local file a verified timestamped
sibling backup, even with the editor backup limit set to zero; transfer never prunes
these backups. Transfers never delete files: other slots in either folder, and any
files left in OneDrive by earlier v2.0.5/v2.0.6 full-set exports (including backups),
stay until you remove them yourself. So that a later import always picks the slot
you just exported, export gives the OneDrive copy a modification time two seconds
after any other slot there when an older slot (for example from another computer)
has a newer time; otherwise the original time is kept. Destination-only local slots
may remain the newest local slot. After import, use Browse or Load newest to open a slot explicitly.

Both files are validated and staged, and import backups are verified, before
replacement starts. Each individual replacement is atomic, but the pair is not a
filesystem transaction. A failure reports the replaced/copied count and backup
paths; do not load a partial set until you retry successfully or restore the backups.
OneDrive synchronization is external and is not guaranteed by a successful local copy.

## Screenshots

These screenshots use synthetic data.

| Player and supplies | Saved items | Vehicles |
| --- | --- | --- |
| ![Player and supplies](docs/screenshots/player-supplies.png) | ![Saved items](docs/screenshots/saved-items.png) | ![Vehicles](docs/screenshots/vehicles.png) |

| Item map | Equipment slots | Bulk targets |
| --- | --- | --- |
| ![Item map](docs/screenshots/item-map.png) | ![Equipment slots](docs/screenshots/equipment-slots.png) | ![Bulk targets](docs/screenshots/bulk-targets.png) |

[Theme and text-size comparison](docs/screenshots/theme-text-comparison.png) · [80% text](docs/screenshots/text-80.png) · [140% text](docs/screenshots/text-140.png)

## Building from source

Python 3.12 with Tk is required. To run the source, double-click `run.bat` or run `py -3.12 native_gui.py`. To build the standalone executable:

```powershell
py -3.12 -m pip install -r requirements-build.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_exe.ps1
```

The result is `dist\ApocalypterSaveEditor\ApocalypterSaveEditor.exe` plus the release archive `dist\ApocalypterSaveEditor.zip`. Run the synthetic regression suite with `py -3.12 -m unittest discover -s tests -p "test_*.py"`. Tests never write to real saves.

To measure load and save speed on a save copy, run `py -3.12 native_gui.py --timing "<copy>\SaveGame1.es3"` (or `ApocalypterSaveEditor.exe --timing ...`, which shows the result in a dialog). It reads the file only and reports read, parse, inspect, World Cleanup planning, a protection-radius change, Item Map planning, and the in-memory save gate. On a 10.8 MB modded save, version 2.0.23 cut opening from about 6.2 s to 1.8 s, the first World Cleanup view from 22.4 s to about 2.4 s, and a one-edit save from about 10.4 s to 1.8 s (measured from source on one PC). Version 2.0.24 cut World Cleanup planning further on an 11.7 MB save, from 5.5 s to 1.7 s, and made a protection-radius change nearly instant (it was 5.2 s). It also cut a save that deletes 10 objects from 13.3 s to 4.4 s; before 2.0.23 that save took 47.8 s. The edited bytes are identical in every version. Opening and saving reuse the already inspected document instead of parsing it again, and only when the text is identical. A deletion save inspects the edited text from its one verification parse instead of parsing it twice. Every safety gate remains: the round-trip re-inspection, the write-time cleanup re-check, the verified backup, the hash check for external changes, and the atomic write.

The frozen parity corpus records 459 synthetic inspections and serializations from the prior JavaScript engine at commit `b3001809485f4a39078faa8fb24a8ecff137e82b`; the native tests also check parser, validation, bulk actions, backups, and desktop behavior.

## Main files

| File | Purpose |
| --- | --- |
| `native_gui.py`, `native_theme.py` | Tkinter interface, themes, and text scaling |
| `editor_model.py`, `bulk_actions.py`, `field_views.py` | Drafts, bulk operations, and field help |
| `es3_*.py` | Lossless parser, validation, serialization, items, vehicles, and world transforms |
| `editor_storage.py`, `native_storage.py`, `storage_primitives.py`, `windows_file_safety.py` | Backup policy, atomic saves, and Windows file safeguards |
| `preferences.py` | Validated editor settings and separate Owned marks |
| `mod_manager.py` | Safe mod zip installation, backups, tracking, and removal |
| `build_exe.ps1`, `ApocalypterSaveEditor.spec`, `requirements-build.txt` | Standalone Windows build |
| `run.bat` | Source-run launcher |
| `tests` | Synthetic regression tests and frozen JavaScript parity fixtures |

## Backups and safety

The setup bar keeps **3** backups per save by default. Opening a supported save immediately creates or verifies a timestamped sibling backup before editing. A confirmed manual save verifies a backup of the preceding bytes before replacing the original. Backups have names like `SaveGame1.es3.20261111T133000123Z.<guid>.original.bak`; an identical verified backup may be reused.

**Keep last** accepts a whole number from 0 to 9,007,199,254,740,991. **Apply** changes the persisted limit and confirms any removal; **Prune now** applies it to the open file. Only exact-format, regular, single-link editor backups of that file are eligible. Unrelated files and unsafe links are not pruned. A recovery point is protected during retention; a limit of 1 rotates it on manual saves.

**0 disables backups**, including on open and manual save, and removes eligible backups when the policy is applied. The editor displays a warning. This deliberately differs from Cargo Hunters' minimum of one backup. An independently exported original copy is never managed by retention.

Autosave is off by default. When enabled it debounces committed edits, toggles, and bulk actions; it does not save while a numeric edit is uncommitted or any draft is invalid. With backups enabled it reuses the verified recovery point rather than creating a backup for every change. Failures pause autosave and retain drafts. A save that succeeded but had a cleanup warning reports both facts and pauses autosave.

Every write validates the edits and checks the source hash for external changes, then flushes a temporary file and uses Windows atomic replacement. Stale files or policies, invalid drafts, missing recovery points, and unsafe links produce explicit errors rather than an unsafe overwrite. Editor settings are stored in `editor_settings.json` next to the exe (or source script); legacy backup, bulk-target, and text-size settings are imported when available. Invalid settings are reported rather than silently replaced.

## Tasks and controls

In every list (Player & Supplies, Vehicles, Saved Items, Item Map, World Cleanup, Mod Manager, and the Review dialog), click a row, then press **Home** or **End** (or Ctrl+Home/Ctrl+End) to select and scroll to the first or last row shown. **End** goes into expanded groups. In World Cleanup's multi-select list, **Shift+Home** and **Shift+End** extend the selection from the focused row to the top or bottom.

Right-click a cell in any list, including Settings, and choose **Copy Cell** for its full text or **Copy Row** for the clicked row's values separated by tabs. This keeps your selection intact, even in World Cleanup.

In **Vehicles** and **Saved Items**, click **Name**, **Value** (number of editable fields), or **Source/Notes** to sort. Click again to reverse the arrow. Each view keeps its own sort while filtering or switching tasks. **Saved Items** starts with **Group by location** off; enable it to sort within location groups.

To keep an object, choose **Mark as owned** in **Vehicles**, **Saved Items**, **Item Map**, or **World Cleanup**. This [deletion lock](#owned-marks) takes effect immediately without saving the game.

To delete a vehicle or item, select it in **Vehicles** or **Saved Items** and choose **Delete selected...** in the details pane. On **Item Map**, select an item marker or list row and use the same button below the map. All three use [World Cleanup](#world-cleanup) rules. **Selecting an attached part can delete the entire vehicle and its cargo**, even if the other rows are filtered out. Check the group in the confirmation. **Unmark selected** cancels the group before saving. If autosave is on, confirming schedules the write without another prompt.

The status bar reports the last action. Switching tasks, including **Show in Saved Items** from the Item Map, replaces that message with the open file's state: no unsaved changes, the number of unsaved changes, or an invalid draft that blocks saving. The World Cleanup radius box reports only a changed radius.

- **Player & Supplies:** edit verified values. **Maximize All** sets health to 100, hunger/thirst/fatigue/radiation to 0, the [fixed endpoints](#fixed-bulk-endpoints), and recognized ammunition, requested ammunition capacities, and Nuts to their configured targets. It leaves armor plates unchanged.
- **Vehicles:** repair verified mounted components or top off verified fuel and uniquely mounted liquids; trailers are never treated as fuel tanks. **Repair & Top Off All** also applies configured targets to verified player and item consumables and sets the [fixed endpoints](#fixed-bulk-endpoints), even when there are no vehicles.
- **Saved Items:** search and group existing instances, inspect their locations and read-only values, and edit verified fields. **Editable only** persists across launches. **Maximize All** also applies to filtered-out items and sets the [fixed endpoints](#fixed-bulk-endpoints). Unknown or ambiguous values are skipped.
- **Item Map:** inspect a read-only world X/Z coordinate plot and distances from the saved player. Click list headers to sort (coordinates sort numerically), filter by saved name/type/tag/location, or enable **Only items with coordinates**. The player and items linked through verified equipment slots, Apocapocket quick slots, inventory references, or nested saved parents are highlighted. Proximity to the player alone never implies ownership. Select a marker or list entry and use **Show in Saved Items** to inspect it, or **Move near player** to stage moving an eligible loose item next to the player (see below); a staged move is plotted at its new spot. Filters affect the list, not the plot; clicking a hidden marker clears the filters to reveal its row. It is not a calibrated image of the in-game map; unresolved positions are listed but not plotted.
  Select a marker or list row, then click **Zoom to selected object** to center a close-up on it, even if it's off-screen. This keeps a closer zoom if you're already zoomed in and is disabled without a selection that has coordinates. **Zoom to player** centers a close-up on the saved player and is unavailable if the player's position cannot be resolved. **Fit map** restores the full extent.
  Use **Zoom in** and **Zoom out**, or scroll the mouse wheel over the map (up to zoom in, down to zoom out), to change the scale. The wheel uses the same steps and limits as the buttons. While zoomed in, drag the map with the left mouse button to move the view; the view stops before the last plotted marker would leave the screen, so at least one marker always stays visible. Clicking a marker still selects it. The first zoom in from the full map centers on the selected row if it has coordinates. Zoom changes the plot only, not the list or the save.
- **Settings:** if the open world save has no settings, this task shows a searchable, read-only preview of the supported settings in the neighboring `SaveSettings.es3`. Previewing keeps your world save and drafts open. Choose **Open SaveSettings.es3** to edit the settings file. If the editor asks to discard world edits, cancel and save them first to keep them. With the settings file open, the player, vehicle and item tasks offer **Load newest save**. Settings in different files are not synchronized.
- **World Cleanup:** delete corpses, loose items and, by explicit override with a warning, protected objects such as enemy vehicles with their attached parts. Blocked groups, including those with an Owned mark, cannot be overridden.
- **Mod Manager:** install BepInEx mods for Apocalypter from local zip files, verify them, and remove them. It works without an open save. The game folder is found from Steam (`appmanifest_4146760.acf`); use **Change...** if it is elsewhere. **Install mod zip...** accepts several zips at once and always installs the BepInEx loader first. Archives containing `BepInEx/...` or the loader are extracted to the game folder; archives with a single plugin folder (for example `Apocaplayer/...`) go to `BepInEx\plugins`. Loose documentation at the root of a `BepInEx/...` archive is not copied. Archives with absolute paths, `..`, drive letters, reserved names, or links are rejected before anything is written. Any existing file a mod replaces (such as another tool's `winhttp.dll` proxy) is listed for confirmation, copied to `BepInEx\apocalypta_editor_backups\<time>-<mod>` and hash-verified first. Every installed file and its SHA-256 hash are recorded in `BepInEx\apocalypta_editor_mods.json`. Status shows **Installed**, **Modified**, **Missing files**, **Needs BepInEx**, or **Untracked** (plugins not installed by the editor). **Remove selected** deletes only unchanged files it installed and restores replaced files from backup. Installing or removing is blocked while `Apocalypter.exe` is running. The editor never launches the game or mod installers; start the game once after installing BepInEx so it can generate its config and log.

**Bulk targets** defaults to Ammo **999**, Consumables **999**, Nuts **900,000**, and Liquids **100%** of each verified capacity. Ammo accepts 0–2,147,483,647; consumables 1–2,147,483,647; Nuts 0–1,000,000; liquid percentages 0–100. The ammo target includes 22-caliber, 9mm, 20-gauge, and arrow capacities, but excludes unrelated capacities. Flashlight battery packs use the ammo target. Food items without saved stack counts are unchanged. Changing targets alone never changes a save.

### Fixed bulk endpoints

Both **Maximize All** buttons (Player & Supplies, Saved Items) and **Vehicles → Repair & Top Off All** always set these values, independent of the bulk targets, when the field is present and a plain, correctly typed number:

| Field | Saved key | Set to |
|---|---|---|
| Health | `Player.value.objs.Health` (float) | 100 |
| Global health copy | `global.value.objs.PlayerHealth` (float) | 100 |
| Armor | `Ammo.value.objs.armor` (float) | 250 |
| Battery capacity | `Ammo.value.objs.ammo_battery_capacity` (int) | 100 |
| Hunger, Fatigue, Sanity | `global.value.objs.Hunger`, `Fatigue`, `Sanity` (float) | 0 |

A saved value outside the editor range, such as negative Hunger (-22), Fatigue (-100) or Sanity, or Armor above the editor limit of 250, is reset to the endpoint instead of being skipped, provided it is a finite number of the expected type. Only these fields and Thirst/Radiation get that reset; other out-of-range values stay read-only. Target ranges are not widened. A draft you typed that is invalid is kept and reported, not overwritten. Armor plates, `Player.SanityAdd`/`SanityRemove`, and other fields are not changed. Single-vehicle Repair and Top Off are unchanged. Sanity is the saved insanity amount, where 0 is sane: the Wild Wasteland mod's Insanity module reads and resets it that way (verified from mod code). 250 Armor is the requested editor target and limit (0-250), not a verified game maximum; one inspected save holds 124.4989, above the old 0-100 limit. How the game handles 250 Armor with or without plates, and which health copy wins on load, are **not verified in game**.

Choose **Wasteland**, **Desert**, **Nuclear Winter**, or **Apocalypse**, with light or dark colors. Use **Text size − / +** to set 80–140% in 10% steps. These settings affect only the editor, not the save.

## Supported fields and limits

Only fields already present with the expected type are exposed. No new fields, objects, items, or references are invented.

| File | Editable fields |
| --- | --- |
| Game slot | `Player.value.objs.Health`, `Ammo.value.objs.armor` (0-250, editor limit); inspected ammunition counts and capacities in `Ammo.value.objs` (nonnegative signed 32-bit integers) |
| Game slot | `global.value.objs.Hunger`, `Thirst`, `Fatigue`, and `Radiation` (0-100, higher is worse), bounded by the inspected gameplay FSM clamps |
| Settings | Peaceful mode, disable thirst/hunger, disable fatigue, map cheat, disable insanity, head bob, FPS, footsteps, toggle ADS |
| Settings | Automatic gearbox, automatic clutch, normalized driving input, bloom, and sharpening; only the top-level keys in the opened settings file change |
| Settings | Master, ambient, engine, boss, ambient music and main-menu music volumes (0-1); FOV (30-120) |
| Game slot | Existing item instances, names, exact references, active state, tags, saved parent references, and available local positions (inspection only) |
| Game slot | Existing item stack `Quantity` values (1-2,147,483,647), per-item `ammo` counts (0-2,147,483,647), and verified item `Condition` scalars (0-100%), including loose world items and camp spares |
| Game slot | Exact verified `flashlight_batteries` packs' existing `batteries` count (0-2,147,483,647); bulk actions use the ammo target (default 999) |
| Game slot | Per-item `Liquid` bounded by that item's valid saved `LiquidCapacity`, or an exact verified prefab identity when capacity is absent; units are left as saved units |
| Game slot | Existing `weaponsAmmoInGun` counters by weapon type (nonnegative signed 32-bit integers); these are **not** per-instance ammunition |
| Game slot | Existing vehicle fuel `Liquid` values, bounded by that vehicle's saved `LiquidCapacity` and labeled in L based on the game's player-facing units |
| Game slot | Engine, radiator, and other existing part `Condition` values independently of mounting; attribution to a vehicle still requires a unique saved parent/mount reference |

These are conservative **editor limits**, not claims about every limit enforced by the game. Edits outside these bounds are rejected rather than silently clamped. An already-saved recognized numeric value outside its editor range is shown **read-only with its reason**, rather than blocking opening or unrelated edits. Its original token is preserved, including on export or save. A file containing only such read-only values can still be inspected and backed up. Incompatible recognized field types and ambiguous scalar structures still fail closed.

The survival values are the actual global scalars, not `Player.SanityAdd`/`SanityRemove` triggers. The inspected Hunger, Thirst, Fatigue, and Radiation FSMs clamp them to 0-100. **Player & Supplies → Currency → Nuts** edits the existing `global.Money` integer, used by the HUD and purchases. The editor accepts whole numbers from 0 to 1,000,000; this is a conservative editor limit, **not a verified game maximum**, and in-game earnings can increase the value afterward. Existing values outside the editor's range remain read-only and unchanged. Player Maximize All and Repair & Top Off All set Nuts to the configured target, 900,000 by default. Armor (0-250), direct Sanity and the separate `global.PlayerHealth` copy (0-100) are editable and set by the bulk actions to the [fixed endpoints](#fixed-bulk-endpoints); plate counts are never changed, and the game may reset Armor when there are no plates. Health, Armor, Battery capacity, and the survival globals are the exception to the read-only rule above: a correctly typed, finite saved value outside the range can be replaced with an in-range value.

Additional driving/graphics toggles were traced to their individual `SaveSettings.es3` Load/Save and UI FSMs. Editing one changes only its explicit top-level settings key; similarly named copies under a slot's `global` wrapper are not synchronized or substituted. Driving copies are displayed read-only in a game slot with instructions to edit the settings file. This is not a promise that duplicate scopes are interchangeable.

Scalar edits do not create, move or delete objects, transfer ownership or modify sanity triggers or unverified settings. Increasing a quantity changes only an existing saved stack; it does not create an item or infer that the object is carried.

The **Saved Items** view lists all existing item objects saved in `newGOArray_Items`, including inactive objects, loose engines, spare parts, supplies, and objects with unknown containers. Filter by saved name, instance reference, or location, then select an item in the table. The adjacent inspector shows its saved identity, available transform details, supported fields, capacity evidence, and read-only reasons.

Different instances with the same friendly name have separate controls and review entries. Changing the selected item or filter keeps other pending edits, including invalid drafts. Autosave updates saved summaries without closing the active inspector. **Reset drafts** discards every draft and returns to the current saved baseline.

World or camp items do not need to be attached to a vehicle or proven to belong to the player before their saved scalar values can be edited. Mounted parts share the same drafts between item and vehicle views, so edits stay consistent with vehicle repair. A parent reference that cannot be resolved is still shown as unknown; this list is not presented as a carried-inventory count.

When an item's saved parent appears uniquely in a matched vehicle's `es3Prefab.refs` map, its location says **Vehicle-associated** unless a specific mount is independently verified. General reference-map membership does not distinguish mounting from storage or prove player possession. Ambiguous maps stay unresolved. General associations never add component-repair or vehicle-top-off targets; those actions require explicit mount/tank evidence.

**Apocapocket quick slots (v2.0.30).** **Item Map** and **Saved Items** show the saved number, for example **Player-owned | Slot 6 (Apocapocket)**. Filter by `Slot 6` to find that item or `Apocapocket` to see all matched slots. The mod temporarily puts weapons in slots 4-6 and ordinary pocket items into the world while saving. Their saved X/Z coordinates are not drop locations. **Move near player** and **Delete selected** are disabled for these slots, and **World Cleanup** blocks deletion even with an override.

Verified from the mod's `SaveSlot` and `Persistence` code and six copied worlds: `Apocapocket.Slots` v3 records a one-based slot number and a URL-encoded instance name. The editor requires a unique slot, name, item and Transform. For a world-root item it checks the mod's saved spot within 2 horizontal units, not the player's position. For weapons saved on the player it requires a player parent link. A verified mapping takes precedence over the native slot label. The user confirmed the slot 4, 5 and 6 assignments in game. The editor does not change the mapping or equip anything.

**Native equipment slots** use the user's supplied slot references only when the saved Player object and transform match the observed player anchor. These labels require the exact parent; Bandage and First Aid additionally require zero local position as specified by the user. An unlisted item does not prove the slot is empty. The user's trailer-container and box-in-trunk labels require matching vehicle prefab and unique saved prefab-reference evidence. These are user-identified locations, not inferred universal identifiers; the box is not the trunk root. Exact parent chains, not item names, determine those labels.

The read-only plot uses saved Unity world X/Z coordinates, not the game's map image. The saved player's root Transform provides its world position; a root object's local position is world position, while a child position is relative to its parent. The editor composes position, rotation and scale only through uniquely identified saved transforms. Missing or malformed parents/transforms, duplicate IDs and cycles stay unresolved and are omitted, not plotted at zero. Distances are horizontal world units from the saved player, not verified meters. The real game has map-related objects, but a calibrated mapping between these coordinates and the game map has not been verified. Select a marker or use the item list to inspect an overlapping item. Plotting and slot inspection do not move or create anything.

Map icons distinguish ammunition, medical supplies, liquids, food, weapons, parts (including car body, interior, gauge, turbo, and supercharger parts), tools, and other items using saved name/tag hints; these visual categories do not establish ownership or editability. A larger person marker labeled **PLAYER** identifies the saved player. Selecting an item displays its horizontal distance and direction from the player: **+X is right and +Z is up** on this plot. Bearings are clockwise from +Z, not verified compass north or relative to the player's facing. Missing item/player positions explicitly make measurements unavailable; coincident X/Z positions have no direction.

Creating, duplicating, or equipping objects and putting items directly into inventory are not supported. They would require verified prefab creation, unique ES3 references, transform hierarchy and sibling state, inventory/slot relationships, and gameplay FSM state that the saves and game code do not prove.

**Move near player** (Item Map and Saved Items) stages moving one *existing* loose world item next to the saved player. Nothing is created or duplicated. Evidence: the game's Easy Save loaders (`ES3Type_Transform`, then `ES3Type_Rigidbody`) restore the Transform `localPosition` and then the Rigidbody world `position`/`rotation`; in the inspected save every loose root item's Rigidbody pose equals its Transform pose. The move therefore rewrites exactly those six numbers (Transform and Rigidbody X/Y/Z) to the same target and keeps rotation and all other bytes. Targets are 1.5 world units in front of the player's saved facing (later moves fan out around the player), 0.5 above the player's saved root, so the item settles under game physics. It is offered only when all of these hold; otherwise the button is disabled with the reason:

- the player is uniquely resolved, not attached to anything, and `PlayerInCar` is saved as 0;
- the item is a root object with a unique reference and Transform, active, with exactly one non-kinematic Rigidbody linked to it whose saved pose matches the Transform;
- no other saved object is parented to it or references it, no decoded Apocapocket slot names it, and it is not a shop item (`ForBuyInt` other than 0).

Attached, stored, equipped, vehicle-mounted, physics-locked and ambiguous items are never moved. The move is staged like any edit: **Review**, **Reset drafts**, the overwrite confirmation, backups, and autosave all apply, and the edited file is re-parsed and verified before it is written. Not verified in game: where the item comes to rest (walls, slopes, or interiors in front of the player can block it) and that the game keeps it there after reloading.

Selecting an item with no safely editable fields explains the limitation. Available unsupported scalar values are shown read-only with reasons. In the inspected saves, loose engines and radiators save `Condition`, and ammo boxes save their own `ammo` count. The pictured Small wheel T1, Small wheel T2, and Armored Street Wheel save condition as a standalone float keyed by the exact instance name: these are editable only with a unique item name and reference and the verified matching prefab. Their scalar has no owner reference, and its name alone does not establish mounting. Use **Saved Items** or that view's **Maximize All**; Vulture wheels at uniquely resolved wheel-hinge parents are also included in vehicle repair. A wheel at the physics-lock parent is not treated as mounted. Other wheels, exhausts, tools, unverified liquids, and growing-item liquids may remain read-only. Grip, radiator cooling, and supercharger power are prefab/gameplay properties, not verified per-instance saved scalars. Unknown timers, growth values, gearing, and purchase-state fields remain unchanged.

Missing-capacity mappings were verified against the installed game's actual prefab IDs and `LiquidAmount` FSM variables:

| Saved prefab base name | Exact ES3 prefab ID | Capacity (saved units) |
| --- | --- | --- |
| `MotorOil_Can_Small` | `5864412579365047585` | 5 |
| `Gasoline_Can` | `6858519991654959144` | 20 |
| `Water_Can_Plastic` | `4230013134874058846` | 13 |
| `Diesel_Barrel` | `608293236901033563` | 150 |
| `MotorOil_Can_Big` | `5623108999256334996` | 30 |
| `radiator_medium_race` | `2169926468007209799` | 14 |
| `Diesel_Can` | `9030660213298172268` | 20 |
| `radiator_medium` | `8205777586039224731` | 9 |
| `radiator_motorcycle` | `2705209445545947911` | 3 |
| `radiator_small` | `5669857674379848146` | 6 |
| `radiator_truck` | `5421126813566889844` | 18 |
| `radiator_truck_big` | `2031828300969920981` | 24 |
| `radiator_truck_ultra` | `3587043590766116916` | 28 |
| `594cc I2 23HP 39Nm Gasoline` | `3634296406011431456` | 2 |
| `3L I5 87HP 172Nm Diesel` | `6089072345908897270` | 5.1 |
| `3.8L V6 165HP 285Nm Gasoline` | `5945172545298182391` | 6 |
| `3.7L I6 145HP 292Nm Gasoline` | `624016700395080820` | 5.3 |
| `5.8L I6 120HP 356Nm Diesel` | `7861181815379186` | 7 |
| `18L V8 335HP 1700Nm Diesel` | `4167795411855106502` | 16 |
| `2.8L V6 115HP 183Nm Gasoline` | `7876660059110608148` | 5 |
| `5.2L V8 230HP 340Nm Gasoline` | `9035087652290305727` | 7 |
| `7L V8 355HP 569Nm Gasoline` | `5126044545507921876` | 9 |
| `1.3L v2 55HP 94Nm Gasoline` | `884780215855984285` | 3.3 |
| `1.2L I4 59HP 87Nm Gasoline` | `6758790462075466819` | 3.3 |
| `2.3L I4 89HP 165Nm Gasoline` | `374403439354623823` | 3.9 |
| `7L I6 165HP 542Nm Diesel` | `1298474360822390476` | 7.5 |
| `8.2L V8 400HP 746Nm Gasoline` | `4674809622967151223` | 10 |
| `11.5L V12 274HP 854Nm Gasoline` | `873555013045931076` | 13 |

Fallback requires the exact base name and matching prefab IDs in **both** the saved object and its reference-matched scalar owner. The inspector displays the capacity source. A present capacity always takes precedence; an invalid present capacity is never replaced with a prefab guess. No `LiquidCapacity` field is inserted into the save. Other or conflicting prefab identities stay read-only. These mappings reflect the inspected game assets, not an assurance for future versions that reuse IDs with changed behavior.

Duplicate object references across item and vehicle arrays are marked ambiguous and withheld from editing. The `akms(Clone)50` instance is labeled by its saved identifier (AKMS); it is not renamed AK47. Its loaded-round counter remains weapon-type scoped; an ammo box's own `ammo` value is separately instance-scoped.

The **Saved items** tab omits the separate **Ammunition by weapon type** field section. Carried ammunition remains editable under **Player & supplies → Supplies**. The underlying weapon-type counters are preserved; existing bulk actions still apply their documented targets.

The **Vehicles** view joins each vehicle to its scalar record by a unique matching ES3 reference. Fuel is editable only when both `Liquid` and `LiquidCapacity` are valid and consistent; the save has no explicit unit label, so L follows the game's player-facing units as described by the user. Engine, radiator, and exhaust condition is shown only when its saved transform parent matches that vehicle's corresponding mount. The three verified wheel prefabs also appear when their unique parent matches a verified Vulture wheel hinge and both vehicle prefab identities agree. A separate vehicle-body damage/condition scalar was not found. Some vehicles, such as trailers (`Trailer_Big`), save no separate record at all, only their world entry; they show **No separate record is saved for this vehicle** and have no fuel or condition values to edit (verified from saves). Vehicles the mod data links to you show **Likely yours:** with the evidence (see **World Cleanup**). Unresolved or ambiguous associations remain read-only with an explanation; the editor does not spawn or relink objects (see **World Cleanup** for the only supported deletion).

**Vehicles saved only in their own record** (verified from saves): some player-assembled vehicles, for example a Vulture body fitted with Rustallion parts, plus the Outrider and motorcycles, are not in `newGOArray_Cars` at all. Their whole GameObject is saved as `objs.owner` inside the vehicle's own PlayMaker record (key equals the object name, such as `Vulture(Clone)1922`), together with its `hinge_engine`, `hinge_radiator`, and `hinge_exhaust` mounts. This holds in every inspected save and its backups, so it is normal, not damage. Earlier versions looked only at `newGOArray_Cars`, so these vehicles were missing and their mounted engine, exhaust, or radiator showed **Unresolved parent / container**. The editor now adds such a record as a vehicle only when the record is a `PMDataWrapper`, its owner is a GameObject named like the record key with a reference used by no listed object, a matching Transform, a prefab ID, and all three mount hinges. Seats parented to references inside that vehicle are shown as associated with it. Parts saved with no parent (for example a gear lever or trunk lying loose) stay loose. These vehicles are leftovers the game does not place in the world: the game loads world objects only from the two lists, the Vulture saved this way was gone in game (user confirmed), and Patrols logged "saved patrol car not found: Vulture(Clone)1922" (inferred for the others). They are never moved and their values are read-only, but World Cleanup can delete them (v2.0.22).

## Owned marks

**Mark as owned** (v2.0.31) locks the **whole deletion group**. Mark a truck and you cannot delete it by selecting a wheel. Mark a tool in the truck and the truck is protected while the tool is attached. Once separated, only objects with their own marks keep that protection. A mark cancels any pending deletion of that group, not unrelated edits. Repair, top-off and otherwise allowed moves still work.

Select an object in **Vehicles**, **Saved Items** or **Item Map**, or select several with Ctrl/Shift-click in **World Cleanup**. **Owned** identifies your marks; **Locked by** names the marked object protecting another row. Search for `Owned` to show just your marks, or choose **World Cleanup → Show → Owned** to see them across all object types without checking **Include protected**. Automatic **Player-owned** inventory labels and **Likely yours** hints are separate.

Choose **Remove owned mark...** on the marked object and confirm (default **No**). Other marks and the usual safety checks still apply. Removing a mark never stages a deletion. **Unmark selected** clears deletion drafts, not ownership; **Reset drafts** also leaves ownership alone.

The source and standalone editors share `%LOCALAPPDATA%\ApocalypterSaveEditor\owned_objects.json` on this Windows account. Marks match the exact saved `_ES3Ref` **and** full instance name, not a position, array index, prefab or filename. The same pair in another save is protected too; a replacement with a different identity is not. These identifiers stayed stable across six inspected save copies. If only an attached part's keyed record remains, use a snapshot listing that part to remove its mark.

This is an **editor-only** lock. It never changes the `.es3` file or in-game ownership, does not travel with save transfers, and cannot prevent despawning or removal by the game, a mod or another tool. Saves, autosaves and edited exports that include deletions recheck the marks before writing.

**Verified on disposable save copies, not in game:** marking cargo blocked deletion through the vehicle or a wheel, including overrides. An unrelated deletion preserved all remaining item and vehicle records byte-for-byte.

## World Cleanup

> **Incident history.** v2.0.15 and v2.0.16 disabled deleting after a player car (`Vulture(Clone)1922`) was missing in game following a v2.0.14 cleanup. The car was also missing after loading the restored, never-cleaned save, so that loss predates World Cleanup; deleting was re-enabled in v2.0.17 with the player protection radius. The v2.0.14 cleanup did delete three Apocapocket quick-slot weapons, because Apocapocket stores slot items URL-encoded (`22_pipe_pistol%28Clone%292456`) and only the plain name was checked; encoded and escaped names are now checked too. If a cleaned save lost something, restore the backup the editor made before that save (`<save>.<time>.original.bak`).

**World Cleanup** removes corpses and loose items from the world to cut clutter and lag. Choose **Corpses**, **Items**, **Vehicles**, **All** or **Owned**. Check **Include protected** to show protected and blocked rows. Enter **Protected**, **Blocked**, **Marked**, **Marked for deletion** or **Can delete** in **Filter** to match only that status, not words inside a reason like `CleanupProtected`. **Owned** matches only explicit marks within the chosen type. Other searches match any part of the name, kind or reason, ignoring case. Click a column header to sort; click again to reverse.

Select rows with Ctrl/Shift-click or Ctrl+A (all shown rows) and choose **Delete selected...**, or use **Delete all shown...** for unprotected rows only. Filtering limits which rows can start a deletion, not which members belong to the selected group. A confirmation previews the names first. Marked objects are removed at the next save or autosave. **Unmark selected** or **Reset drafts** cancels before then. Keep backup retention above zero for a verified recovery copy.

**Player protection radius:** objects inside the chosen horizontal (X/Z) distance require manual confirmation. Height is ignored. The default is 100 world units; set 25 to 5,000 in **Keep everything within**. Increasing the radius drops marks now inside it unless explicitly overridden. Distances are world units, the same as the Item Map; Unity units are conventionally meters, but that is not verified in game. If the player position or a group's root position cannot be resolved, that group cannot be deleted. The **From player** column shows each distance. When saving, the editor re-checks every marked object against all protections with a 25-unit floor.

Evidence (verified from game data; reload confirmed in game by the user, see below): the game saves its world objects from the `newGOArray_Items` and `newGOArray_Cars` lists (`Save_NewGO_ArrayList`), and its own `DeleteDestroyedItems` handling removes a destroyed object only from those lists; no game script deletes saved keys, so saves normally keep stale per-object records (81 in the inspected save). Deletion therefore removes the object's list entry and its own record keyed by its exact name, matching the game's destroyed-object state, and changes nothing else. The edited file must re-parse, keep every other top-level record byte-identical, keep every surviving list entry, and contain no reference to any deleted ID, or nothing is written.

Objects with status **Can delete** need no override: active loose objects in those lists with a unique reference and Transform, nothing attached, outside the radius, and not mentioned anywhere else in the save.

**Protected objects (manual override, v2.0.19; multi-select v2.0.20).** Select rows yourself and choose **Delete selected...**; **Delete all shown...** never overrides. A warning (default **No**) identifies the group and its protections. For a single group it lists all attached world objects; large batch previews are abbreviated. The game or a mod may respawn objects or fail to load the save. The approval is stored per group and re-checked against the hard blocks when saving. Overridable protections:

- inside the player protection radius;
- the object is a vehicle (`newGOArray_Cars`);
- parts are attached to it, or it is attached to another object. Selecting any part selects its whole group: the root object and everything attached to it (through saved parents, the vehicle's mount hinges, or its prefab references), each with its own record, so nothing is left orphaned;
- mod keys named only by the group's own references: `WildWasteland.LightSwitches.<ref>` and `apocasaver.object.<ref>.hinge-rotation` are removed with it. Verified from `WildWasteland.dll`: both are built from the live object's ES3 reference and read only while that object exists;
- exact names in Wild Wasteland's `CleanupProtected` string array and exact weapon entries in the recognized `Apocaunloader.Magazines` v1 ledger (v2.0.29). Verified from mod code: `SaveCleanup` tests live objects against a set of names even though the list can outlive the objects. `MagazineLedger` looks up ammo by name when a weapon is drawn. Neither record requires the object to exist, and both records are preserved unchanged. A quick-slot entry for the same weapon still blocks the entire group. Verified on a disposable save copy, not reloaded in game;
- inactive (hidden) objects and shop items;
- vehicles saved only in their own record (v2.0.22), such as the Vulture: the record is removed together with leftover part records parented inside it (engines, radiators, items stored in it, which have no world object either) and its own Wild Wasteland keys;
- likely yours, shown so you can decide (verified from `WildWasteland.dll`, decoded exactly from the save): the car Wild Wasteland records as the one you last drove (`lastCar` in `WildWasteland.Perks.Merchants.v1`; when that car is gone the merchant perk falls back to the nearest car, so the name is left in place), the trailer Patrols saved as hitched to it, and vehicles Patrols marks as entered by you (**You have sat in this vehicle**, which includes enemy cars you have looted);
- Apocapatrol's patrol record lists it. Verified from `WildWasteland.dll` (`PatrolPersistence`): a saved patrol car that is not found is logged ("saved patrol car not found") and its traffic slot is retired; the record is rewritten without it at the next in-game save.

**Blocked (never deleted, even with override):** groups containing an [Owned mark](#owned-marks); the player and anything carried, equipped or stored by your character; Apocapocket quick-slot items and unrecognized encoded mod references; objects whose identity or parent cannot be uniquely resolved; a vehicle when the saved player may be inside one (`PlayerInCar` not 0) or is parented to it; groups whose root position cannot be read; and any group whose name, reference or Transform is still used by other saved data that is not proven safe to remove. When one member blocks an entire vehicle, the other parts show the group name and the reason.

In a copy of the user's save from December 30, 2026 (12:09 PM MST), 17 enemy and patrol vehicles (PipeRats and motorcycles with up to 21 attached parts each) and 238 attached parts became overridable; 29 items and 1 vehicle stayed blocked; with v2.0.20 all 18 vehicles and 257 parts are selectable and only 10 player-owned or Apocapocket items stay blocked. With v2.0.22 the 10 record-only vehicles (Vulture, Outrider, 7 motorcycles, a PipeRat) are listed too; deleting all of them in a copy removed 48 records (vehicles, 38 leftover part records and mod keys), about 970 KB, left no ID from them anywhere, and kept every other record byte-identical. Deleting one PipeRat group removed 22 objects and 12 of its own keys, left every other record byte-identical, and re-planned cleanly. **Verified in game by the user, December 30, 2026, on 1 save:** after deleting objects with World Cleanup in v2.0.22, the save loaded normally and the player's own items were intact. Still not verified in game: that static spawners or patrol traffic do not respawn deleted objects, and that world units are meters. Turning off Wild Wasteland's own cleanup does not change these guards; the editor reads the save, not that setting.

## Format and compatibility

Inspected against local `SaveGame1.es3`, `SaveGame2.es3`, and `SaveSettings.es3`, with additional read-only assembly and prefab/FSM checks on November 12, 2026. No explicit save-schema marker was observed; support is **structural**, not a guarantee for every release.

**Verified build: Steam build 27533858** (HotRod Pack update, installed December 22, 2026). On December 23, 2026 the installed `data.unity3d` was re-inspected read-only: all 57 item prefab IDs above (26 counters, 28 liquids, 3 wheels) still name the same prefabs; every counter's saved field (`Quantity`, `ammo`, `batteries`) is still in its prefab FSMs; all 28 fallback capacities still match each prefab's `LiquidCapacity` FSM variable; and the Vulture/trailer prefab IDs, wheel-hinge and container keys, player anchor, and equipment-slot IDs are unchanged. Every prefab ID referenced by the inspected local saves still exists in this build. The update adds cars (Grimrod, Roadreaper, and Cutthroat have no pre-update evidence) and car parts; vehicles use their saved fuel fields, and new parts appear with the part icon on the Item Map. Liquid prefabs with conflicting FSM capacities (for example barrels and `rustallion_radiator`) are intentionally not given fallback capacities. The inspected saves predate this build; an edited save from this build has not been loaded in game.

Mapping evidence in the installed Unity 2020.3.49f1 `data.unity3d`: `sharedassets1.assets` oil/gasoline/water GameObjects 13681/8948/20904 have matching ES3Prefab IDs and `LiquidAmount` FSMs 105672/104007/108401; their live capacity variables are 5/20/13. `level1` survival FSMs 11831/11833/11842/11836 clamp Hunger/Thirst/Fatigue/Radiation from 0 to 100. Per-key settings Load/Save FSMs 13403/12636/11994/12123/13387 correspond to automatic gearbox/autoclutch/normalized input/bloom/sharpen. These assets were inspected in memory only; the editor needs no installation assets at runtime.

Additional `sharedassets1.assets` evidence: Diesel Barrel and big oil can GameObjects 31081/32544 have `LiquidAmount` FSMs 112013/112440 with capacities 150/30; the medium race radiator GameObject 24474 has a cap-child `LiquidAmount` FSM 109626 with capacity 14. Wheel GameObjects 19728/24165/10145 use `saveItemVar` FSMs 103785/103388/104446 to save and load `Condition` by object name; their HUD FSMs 107940/109448/104440 identify the three wheel labels. Vulture GameObject 9130's ES3Prefab 108980 maps the verified wheel-hinge keys to four transforms, separately from its PhysicsLock transform. A current save value matching a screenshot is suggestive, not proof of the same instance.

Additional liquid evidence: engine GameObjects 8943/12433 have cap-child `LiquidAmount` FSMs 107368/106676 that clamp engine oil at 2/6; radiator GameObjects 20476/20449 have cap FSMs 108196/108178 clamping water at 6/3. Their save/load FSMs persist the matching liquid value. Other engine/radiator IDs in the table were checked against their corresponding cap, clamp, and save/load FSMs. Diesel_Can GameObject 22228 has `LiquidAmount` FSM 108841 with capacity 20. Decimal capacities in the table round to Unity's stored single-precision floats; the editor also accepts their nine-digit serialized representations.

`first_aid_1` and `weed_bag` expose their existing stack `Quantity` under **Saved Items** and use the configured consumables target for bulk actions. The First Aid prefab's item-use UI displays “Health +50”; that is its per-use effect, not the editable stack count. The Weed prefab displays `Weed` and formats its saved `Quantity` as a piece count. A First Aid parent that resolves only through a vehicle prefab reference is labeled vehicle-associated, not claimed to be a particular mounted part or box; unresolved parent/container references remain unresolved. `plant_weed` is a distinct growing object, not the pictured Weed stack. `blastlance_1` objects in the inspected save have a zero `Quantity`, but prefab save/load FSM 110681 does not establish it as an ammunition counter, so it remains read-only; plant/dew-collector liquids without a verified capacity also remain unchanged.

Currency evidence: `level1` HUD FSM 11830 converts global `Money` to its HUD text; global save/load FSM 13238 saves and loads the `global` record. `sharedassets1.assets` purchase FSM 103214 labels prices “Nuts” and compares `Money` with `BuyValue`; sell FSM 103560 adds `PriceInt` to `Money`. The editable ceiling is not derived from those actions. Real game reload of an edited currency value has not been verified.

Bulk counter evidence: `sharedassets1.assets` bandage GameObject 18626 save/load FSM 104971 persists `Quantity`; repair-box Small/Medium/Large GameObjects 34453/28030/27034 use save/load FSMs 103376/105185/111705 for the `UseRepair` quantity. Ammo-box save/load FSMs persist `ammo`, including 103900 (20 gauge), 111217 (9mm), and 105996 (7.62mm). The editor requires the exact verified prefab name and matching object/owner prefab IDs before applying these item count targets. Other counters remain unchanged.

First Aid and Weed stack evidence: `first_aid_1` prefab ID `3955095449936337101` has a `Quantity` comparison/destruction FSM and save/load FSM 111458 that persists `Quantity`; UI FSM 103333 identifies “First Aid” and “Health +50”. `weed_bag` prefab ID `2856772050428381491` uses `Quantity` for its displayed piece count, its use FSM reads that counter, and save/load FSM 112107 persists it. The displayed benefits are prefab behavior; only the existing saved count is editable.

Repair & Top Off's additional verified consumables include arrow prefab `3766863323530176910` (`ammo`, save FSM 111942), sanity pills `4398581480533230246` (`Quantity`, FSM 108906), cigarette `7947724335221001397` (FSM 111069), and cigar `6706846953073870613` (FSM 105536). Item targets require matching exact prefab name and object/owner prefab IDs. Inspected cooked/raw meats, cooked animals, and `dogfood_can` have food-use FSMs but no verified saved stack counter; they are left unchanged rather than inventing quantities or spawning objects.

The consumable-count re-audit also identified `flashlight_batteries` prefab `6027655925999442117`: save/load FSM 107581 persists the integer `batteries`, UI FSM 107578 displays that count, and pickup FSM 107576 transfers units into player `ammo_battery` and subtracts them from the pack. These packs are editable under **Saved Items** and included under the ammo target (default 999). A missing, invalid, or ambiguously owned pack counter is never created or substituted. The bulk actions cover all 26 verified item-counter prefab variants, all 10 recognized carried-ammo counts and recognized weapon-type counters within their respective scopes.

Unsupported food is explicit: the inspected saves contain `Lizard_Dead`, `Scorpion_Small_Dead`, and `Lizard_cooked` instances without matched count records. Their food-use actions, plus those for rats, spiders, raw/cooked meats and `dogfood_can`, consume/destroy individual objects instead of loading a saved stack count. Turning those into 999 units would require creating objects, which this editor does not do. Maggot-farm `meat` is production/feeding state controlled by farm/timer FSMs, not a verified consumable stack; Blastlance `Quantity` is not established as ammunition. These values, growth/timers, armor plates, and other ammunition capacities remain unchanged.

Settings use ordinary typed entries such as:

```json
{"peacefulMode":{"__type":"bool","value":false}}
```

PlayMaker data uses a nonstandard inline value, for example:

```text
{"Health":{"__type":"float"100}}
```

**Do not run the game save through a standard JSON parser and serializer.** The parser understands both formats and records exact scalar source spans. Serialization replaces only edited numeric or boolean tokens, preserving unknown content, 64-bit reference literals, ordering, whitespace, line endings, escapes, and a UTF-8 BOM. A no-change roundtrip returns identical text; original-copy export uses the exact baseline bytes.

Only UTF-8 text up to 64 MiB, with at most 4,000,000 values nested at most 150 levels deep, is accepted. Heavily modded worlds have produced 16.7 MB saves with about 856,000 values. Invalid UTF-8, encrypted/binary data, duplicate keys, malformed syntax, excessive nesting, unknown files, and incompatible recognized field types are rejected explicitly. Opening applies the saved recovery/retention policy without modifying the source. Only confirmed manual Save or explicitly enabled autosave replaces the source.

## Troubleshooting

- **No save found:** use **Browse...** and select an existing `.es3` file. The game installation directory is not the save directory.
- **Save contains only zero bytes:** this file has no readable save data; it is not an encrypted save. Keep it and any mod sidecars intact. Use **Browse...** to open a separate copy of a known-good backup or cloud save. If the backup ends in `.bak`, rename the copy to `.es3`. **Load newest** will not silently fall back to an older slot.
- **Save changed externally:** close the game, reopen the current save, and restage the desired edits; stale data is never overwritten.
- **Autosave stopped or backup cleanup is incomplete:** resolve the displayed filesystem or backup error, apply retention again if needed, then turn autosave off and on to retry.
- **Settings cannot be read or saved:** check permissions for `editor_settings.json` next to the executable. Linked, malformed, or invalid settings are rejected.
- **Owned marks changed or cannot be read:** reopen the save after changes in another editor. If the file is damaged, restore a known-good copy of `owned_objects.json` before editing. Invalid, linked or oversized lists (editor limit: 4 MiB) are rejected, not silently overwritten.
- **Some controls are off-screen:** use the outer scrollbars, resize the window, or decrease text size. The inspector has its own vertical scrollbar.
- **An item has no editable fields or map marker:** its saved data, identity, capacity, or transform may not be sufficiently verified. It remains unchanged.
