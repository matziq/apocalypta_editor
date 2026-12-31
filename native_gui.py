"""Tk desktop interface for the native save editor."""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
import math
import os
import re
import sys
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import es3_delete
import preferences
from editor_model import EditorModel
from editor_storage import EditorStorage
from es3_document import inspect_document
from es3_parser import at, decode_save_text
from field_views import describe_fields
import mod_manager
from native_theme import THEME_LABELS, apply as apply_theme
from save_transfer import ONEDRIVE_SAVES, prepare_transfer, transfer_saves
from storage_primitives import read_bounded
from windows_file_safety import fingerprint


def game_save_folder() -> Path:
    profile = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(profile) / "AppData" / "LocalLow" / "SawyerK Games" / "Apocalypter"


# Vanilla slots plus the Wild Wasteland mod's world saves (same names its loader accepts).
SAVE_SLOT = re.compile(r"(SaveGame[0-9]+|WW_(?:live|save|auto)-[0-9a-f]{32})\.es3", re.IGNORECASE)


def newest_save_slot(folder: Path) -> Path | None:
    slots = [path for path in folder.iterdir() if SAVE_SLOT.fullmatch(path.name) and path.is_file()]
    if not slots:
        return None
    slots.sort(key=lambda path: path.name)
    slots.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
    return slots[0]


def map_item_kind(name: str, tag: str = "") -> str:
    words = set(re.findall(r"[a-z0-9]+", (name + " " + tag).casefold()))
    if re.search(r"\d+\s*hp\b", name.casefold()):
        return "part"
    for kind, keywords in (
        ("ammo", {"ammo", "ammunition", "arrow", "batteries"}),
        ("medical", {"bandage", "aid", "medical", "pills"}),
        ("part", {"engine", "radiator", "wheel", "exhaust", "armor", "bumper", "door", "hood",
                  "trunk", "turbo", "supercharger", "gauge", "gearlever", "steeringwheel", "seat",
                  "spikes", "windshield", "headlight", "firewall", "divider", "roofrack",
                  "suspension"}),
        ("liquid", {"water", "gasoline", "diesel", "oil", "liquid"}),
        ("food", {"food", "dogfood", "meat", "cooked", "lizard", "rat", "scorpion"}),
        ("weapon", {"weapon", "gun", "rifle", "pistol", "shotgun", "akms", "blastlance"}),
        ("tool", {"tool", "repairbox", "wrench", "hammer", "flashlight"}),
    ):
        if words & keywords:
            return kind
    return "other"


def map_player_relation(point: dict | None, player: dict | None) -> str:
    if player is None:
        return "Distance and direction unavailable: player position unresolved."
    if point is None:
        return "Distance and direction unavailable: item position unresolved."
    scale = max(1.0, *(abs(p[axis]) for p in (point, player) for axis in ("x", "z")))
    dx, dz = (point[axis] / scale - player[axis] / scale for axis in ("x", "z"))
    distance = math.hypot(dx, dz) * scale
    if dx == dz == 0:
        return "Horizontal distance: 0.00 world units; same X/Z position as player."
    bearing = math.degrees(math.atan2(dx, dz)) % 360
    directions = ("+Z (up)", "+X / +Z (upper right)", "+X (right)",
                  "+X / -Z (lower right)", "-Z (down)", "-X / -Z (lower left)",
                  "-X (left)", "-X / +Z (upper left)")
    direction = directions[int((bearing + 22.5) // 45) % 8]
    amount = (f"{distance:.2f}" if distance < 1e9 else f"{distance:.3g}"
              if math.isfinite(distance) else "beyond numeric range")
    return (f"Horizontal distance: {amount} world units; direction: {direction}; "
            f"bearing: {bearing:.2f} deg clockwise from +Z (not compass north).")


def tree_rows(tree) -> list[str]:
    """Rows in display order, including the children of expanded rows."""
    rows = []

    def walk(parent):
        for row in tree.get_children(parent):
            rows.append(row)
            if tree.item(row, "open"):
                walk(row)

    walk("")
    return rows


def jump_tree(tree, end: bool, extend: bool = False) -> str:
    """Home/End: select the first or last shown row; Shift extends a multi-row selection."""
    top = tree.get_children("")
    if not top:
        return "break"
    if extend and str(tree.cget("selectmode")) == "extended":
        rows = tree_rows(tree)
        anchor = tree.focus()
        if anchor in rows:
            target = rows[-1] if end else rows[0]
            first, last = sorted((rows.index(anchor), rows.index(target)))
            tree.selection_set(rows[first:last + 1])
            tree.see(target)
            return "break"
    target = top[-1] if end else top[0]
    while end and tree.item(target, "open") and tree.get_children(target):
        target = tree.get_children(target)[-1]
    tree.selection_set(target)
    tree.focus(target)
    tree.see(target)
    return "break"


class ToolTip:
    def __init__(self, widget, text):
        self.widget, self.text, self.window, self.timer = widget, text, None, None
        widget.bind("<Enter>", self.schedule, add=True)
        widget.bind("<Leave>", self.hide, add=True)
        widget.bind("<Destroy>", self.hide, add=True)

    def schedule(self, _event=None):
        self.timer = self.widget.after(600, self.show)

    def show(self):
        if self.window or not self.text or not self.widget.winfo_exists():
            return
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{self.widget.winfo_rootx() + 12}+{self.widget.winfo_rooty() + self.widget.winfo_height()}")
        ttk.Label(self.window, text=self.text, wraplength=420, padding=8, relief="solid").pack()

    def hide(self, _event=None):
        if self.timer:
            self.widget.after_cancel(self.timer)
            self.timer = None
        if self.window:
            self.window.destroy()
            self.window = None


class EditorGUI(tk.Tk):
    def __init__(self, settings_file=None, legacy_dir=None, *, startup_path=None, discover_latest=True,
                 start_zoomed=False):
        super().__init__()
        self.title("Apocalypter Save Editor")
        self.geometry("1280x720")
        self.minsize(720, 480)
        if start_zoomed:
            try:
                self.state("zoomed")
            except tk.TclError:
                pass
        if legacy_dir is None and settings_file is None:
            local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
            legacy_dir = Path(local) / "ApocalypterSaveEditor"
        self.storage = EditorStorage(Path(settings_file) if settings_file else preferences.settings_path(),
                                     Path(legacy_dir) if legacy_dir else None)
        self.model = None
        self.uncommitted = set()
        self.pending_autosave = None
        self.pending_resize = None
        self.pending_startup = None
        self.autosave_failed = False
        self.active_task = "Player & Supplies"
        self.selection = None
        self.colors = {}
        self.detail_canvas = None
        self.map_canvas = None
        self.map_draw = None
        self.scaled_trees = []
        self.settings = self.storage.settings()
        self.path_var = tk.StringVar()
        self.limit_var = tk.StringVar(value=str(self.settings["backupLimit"]))
        self.theme_var = tk.StringVar(value=THEME_LABELS[self.settings["worldTheme"]])
        self.dark_var = tk.BooleanVar(value=self.settings["dark"])
        self.autosave_var = tk.BooleanVar(value=self.settings["autosave"])
        self.status_var = tk.StringVar(value="Choose a save to begin. Saves are never changed until you save or enable autosave.")
        self.warning_var = tk.StringVar()
        self.filter_var = tk.StringVar()
        self.tree_sorts = {}
        self.group_items = tk.BooleanVar(value=False)
        self.editable_only = tk.BooleanVar(value=self.settings["editableOnly"])
        self._build()
        self.copy_menu = tk.Menu(self, tearoff=False)
        self.bind_class("Treeview", "<Button-3>", self._show_copy_menu)
        for sequence, end, extend in (("<Home>", False, False), ("<End>", True, False),
                                      ("<Control-Home>", False, False), ("<Control-End>", True, False),
                                      ("<Shift-Home>", False, True), ("<Shift-End>", True, True)):
            self.bind_class("Treeview", sequence,
                            lambda event, end=end, extend=extend: jump_tree(event.widget, end, extend))
        self._theme()
        self._render_task()
        self._backup_warning()
        self.protocol("WM_DELETE_WINDOW", self.close)
        if startup_path is not None:
            self.pending_startup = self.after_idle(lambda: self._startup(lambda: self.open_path(Path(startup_path))))
        elif discover_latest:
            self.pending_startup = self.after_idle(lambda: self._startup(self.load_latest))

    def _startup(self, callback):
        self.pending_startup = None
        callback()

    def _build(self):
        viewport = ttk.Frame(self)
        viewport.pack(fill="both", expand=True)
        viewport.columnconfigure(0, weight=1)
        viewport.rowconfigure(0, weight=1)
        self.outer_canvas = tk.Canvas(viewport, highlightthickness=0)
        self.outer_canvas.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(viewport, orient="vertical", command=self.outer_canvas.yview)
        horizontal = ttk.Scrollbar(viewport, orient="horizontal", command=self.outer_canvas.xview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.outer_canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        shell = ttk.Frame(self.outer_canvas, padding=8)
        self.shell = shell
        self.shell_window = self.outer_canvas.create_window(0, 0, window=shell, anchor="nw")
        self.outer_canvas.bind("<Configure>", self._resize_shell)
        shell.bind("<Configure>", self._resize_map_shell)
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(3, weight=1)
        setup = ttk.LabelFrame(shell, text="Setup", padding=8)
        setup.grid(row=0, column=0, sticky="ew")
        setup.columnconfigure(1, weight=1)
        ttk.Label(setup, text="Save file").grid(row=0, column=0, sticky="w")
        ttk.Entry(setup, textvariable=self.path_var, state="readonly").grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(setup, text="Browse...", command=self.browse).grid(row=0, column=2, padx=2)
        ttk.Button(setup, text="Load newest", command=self.load_latest).grid(row=0, column=3, padx=2)
        row = ttk.Frame(setup)
        row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        ttk.Label(row, text="Keep last").pack(side="left")
        ttk.Entry(row, textvariable=self.limit_var, width=6).pack(side="left", padx=5)
        ttk.Label(row, text="backups").pack(side="left")
        ttk.Button(row, text="Apply", command=self.apply_limit).pack(side="left", padx=5)
        ttk.Button(row, text="Prune now", command=self.prune).pack(side="left")
        ttk.Label(row, textvariable=self.warning_var, style="Danger.TLabel").pack(side="left", padx=8)
        transfer_row = ttk.Frame(setup)
        transfer_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        ttk.Button(transfer_row, text="Export Saves to OneDrive",
                   command=lambda: self.transfer_onedrive(importing=False)).pack(side="left")
        ttk.Button(transfer_row, text="Import Saves from OneDrive",
                   command=lambda: self.transfer_onedrive(importing=True)).pack(side="left", padx=5)
        nav = ttk.Frame(shell)
        nav.grid(row=1, column=0, sticky="ew", pady=(10, 4))
        ttk.Label(nav, text="Choose a task:").pack(side="left", padx=(0, 8))
        for task in ("Player & Supplies", "Vehicles", "Saved Items", "Item Map", "World Cleanup", "Settings", "Mod Manager"):
            ttk.Button(nav, text=task, command=lambda name=task: self.show_task(name)).pack(side="left", padx=2)
        controls = ttk.Frame(shell)
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        ttk.Button(controls, text="Quick start help", command=self.help).pack(side="left")
        ttk.Button(controls, text="Bulk targets", command=self.targets_dialog).pack(side="left", padx=5)
        ttk.Checkbutton(controls, text="Autosave on change", variable=self.autosave_var,
                        command=self.set_autosave).pack(side="left", padx=5)
        ttk.Button(controls, text="Save changes", style="Select.TButton", command=self.save).pack(side="left", padx=5)
        more = ttk.Menubutton(controls, text="More actions")
        menu = tk.Menu(more, tearoff=False)
        menu.add_command(label="Review staged changes", command=self.review_changes)
        menu.add_command(label="Export edited copy...", command=lambda: self.export_copy(edited=True))
        menu.add_command(label="Export original copy...", command=lambda: self.export_copy(edited=False))
        menu.add_command(label="Reset drafts", command=self.reset_drafts)
        more.configure(menu=menu)
        more.pack(side="left", padx=5)
        appearance = ttk.Frame(shell)
        appearance.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(appearance, text="Theme").pack(side="left", padx=(0, 4))
        theme = ttk.Combobox(appearance, width=15, state="readonly", textvariable=self.theme_var,
                             values=list(THEME_LABELS.values()))
        theme.pack(side="left")
        theme.bind("<<ComboboxSelected>>", self.set_appearance)
        ttk.Checkbutton(appearance, text="Dark", variable=self.dark_var, command=self.set_appearance).pack(side="left", padx=5)
        ttk.Label(appearance, text="Text size").pack(side="left", padx=(8, 4))
        self.minus = ttk.Button(appearance, text="-", width=3, command=lambda: self.change_font(-10))
        self.minus.pack(side="left")
        ToolTip(self.minus, "Decrease interface text size.")
        self.size_label = ttk.Label(appearance)
        self.size_label.pack(side="left", padx=4)
        self.plus = ttk.Button(appearance, text="+", width=3, command=lambda: self.change_font(10))
        self.plus.pack(side="left")
        ToolTip(self.plus, "Increase interface text size.")
        self.task_frame = ttk.Frame(shell)
        shell.rowconfigure(3, weight=0)
        shell.rowconfigure(4, weight=1)
        self.task_frame.grid(row=4, column=0, sticky="nsew")
        ttk.Label(shell, textvariable=self.status_var, anchor="w", relief="sunken", padding=5).grid(
            row=5, column=0, sticky="ew", pady=(8, 0))
        self._render_task()

    def _theme(self):
        self.colors = apply_theme(self, self.settings["worldTheme"], self.settings["dark"], self.settings["fontSize"])
        self.outer_canvas.configure(background=self.colors["canvas"])
        self.size_label.configure(text=f'{self.settings["fontSize"]}%')
        self.minus.state(["disabled"] if self.settings["fontSize"] <= 80 else ["!disabled"])
        self.plus.state(["disabled"] if self.settings["fontSize"] >= 140 else ["!disabled"])
        self._apply_task_theme()
        if self.detail_canvas is not None:
            self.detail_canvas.configure(background=self.colors["canvas"])
        if self.map_canvas is not None:
            self.map_canvas.configure(background=self.colors["entry"], highlightbackground=self.colors["line"])
            self.map_draw()
        for tree, columns in self.scaled_trees:
            self._scale_tree(tree, columns)
        self._schedule_resize()

    def _scale_tree(self, tree, columns):
        size = self.settings["fontSize"]
        previous = getattr(tree, "_font_scale", None)
        if previous == size:
            return
        for column, min_width, base_width in columns:
            width = (base_width * size / 100 if previous is None
                     else int(tree.column(column, "width")) * size / previous)
            tree.column(column, minwidth=round(min_width * size / 100), width=round(width))
        tree._font_scale = size

    def _register_tree(self, tree, columns):
        self.scaled_trees.append((tree, columns))
        self._scale_tree(tree, columns)

    def _show_copy_menu(self, event):
        tree = event.widget
        if tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return
        row = tree.identify_row(event.y)
        column = tree.identify_column(event.x)
        if not row or not column:
            return
        # Snapshot the clicked row, not the selection (which may include other cleanup targets).
        columns = tree["displaycolumns"]
        if "#all" in columns:
            columns = tree["columns"]
        cells = [str(tree.item(row, "text"))] + [str(tree.set(row, key)) for key in columns]
        cell = cells[int(column[1:])]
        menu = self.copy_menu
        menu.delete(0, "end")
        menu.add_command(label="Copy Cell", command=lambda: self._copy_text(cell))
        menu.add_command(label="Copy Row", command=lambda: self._copy_text("\t".join(cells)))
        menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _copy_text(self, text):
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError as exc:
            self.error("Could not copy to clipboard", exc)

    def _schedule_resize(self):
        if self.pending_resize:
            self.after_cancel(self.pending_resize)
        self.pending_resize = self.after_idle(self._run_resize)

    def _run_resize(self):
        self.pending_resize = None
        self._resize_shell()

    def _resize_shell(self, event=None):
        if not self.outer_canvas.winfo_exists():
            return
        width = max(self.outer_canvas.winfo_width(), self.shell.winfo_reqwidth())
        height = max(self.outer_canvas.winfo_height(), round(680 * self.settings["fontSize"] / 100))
        if self.active_task == "Item Map" and self.model is not None:
            height = max(height, self.shell.winfo_reqheight())
        self.outer_canvas.itemconfigure(self.shell_window, width=width, height=height)
        self.outer_canvas.configure(scrollregion=(0, 0, width, height))

    def _resize_map_shell(self, _event):
        if self.active_task == "Item Map":
            self._schedule_resize()

    def _backup_warning(self):
        self.warning_var.set("Backups off: saving overwrites the original." if self.settings["backupLimit"] == 0 else "")

    def error(self, title, error):
        self.status_var.set(str(error))
        messagebox.showerror(title, str(error), parent=self)

    def set_appearance(self, _event=None):
        world = next(key for key, label in THEME_LABELS.items() if label == self.theme_var.get())
        try:
            self.settings = self.storage.update_settings({"worldTheme": world, "dark": self.dark_var.get()})
            self._theme()
        except (OSError, ValueError) as exc:
            self.theme_var.set(THEME_LABELS[self.settings["worldTheme"]])
            self.dark_var.set(self.settings["dark"])
            self.error("Appearance not saved", exc)

    def change_font(self, step):
        value = max(80, min(140, self.settings["fontSize"] + step))
        try:
            self.settings = self.storage.update_settings({"fontSize": value})
            self._theme()
        except (OSError, ValueError) as exc:
            self.error("Text size not saved", exc)

    def set_autosave(self):
        try:
            self.settings = self.storage.update_settings({"autosave": self.autosave_var.get()})
            self.autosave_failed = False
            if not self.settings["autosave"] and self.pending_autosave:
                self.after_cancel(self.pending_autosave)
                self.pending_autosave = None
            if self.settings["autosave"] and self.model and self.model.drafts:
                self.schedule_autosave()
        except (OSError, ValueError) as exc:
            self.autosave_var.set(self.settings["autosave"])
            self.error("Autosave preference not saved", exc)

    def set_editable_only(self):
        try:
            self.settings = self.storage.update_settings({"editableOnly": self.editable_only.get()})
            self._refresh_tree()
        except (OSError, ValueError) as exc:
            self.editable_only.set(self.settings["editableOnly"])
            self.error("Item filter not saved", exc)

    def apply_limit(self):
        try:
            text = self.limit_var.get()
            if not text.isascii() or not text.isdecimal():
                raise ValueError("Backup limit must be a nonnegative whole number.")
            if int(text) > 9007199254740991:
                raise ValueError("Backup limit cannot exceed 9007199254740991.")
            if not messagebox.askyesno(
                    "Confirm backup retention",
                    ("Disable backups and remove all eligible editor backups for the open file?"
                     if int(text) == 0 else
                     f"Keep at most {text} eligible backups for the open file and remove older ones?")
                    + "\n\nUnrelated files are not removed.",
                    parent=self, default="no"):
                return
            warning = self.storage.apply_backup_limit(int(text))
            self.settings = self.storage.settings()
            self._backup_warning()
            self.status_var.set(warning or "Backup limit applied.")
        except (OSError, ValueError) as exc:
            self.error("Backup limit not applied", exc)

    def prune(self):
        try:
            if not messagebox.askyesno("Confirm backup pruning",
                                      "Apply the current retention limit to eligible backups for this save?",
                                      parent=self, default="no"):
                return
            warning = self.storage.prune_now()
            self.status_var.set(warning or "Backup retention applied.")
        except (OSError, ValueError) as exc:
            self.error("Backups not pruned", exc)

    @contextmanager
    def _busy(self, message):
        """Show a wait cursor and status while blocking work runs on the UI thread."""
        previous = self.cget("cursor")
        self.status_var.set(message)
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            yield
        finally:
            self.configure(cursor=previous)

    def _can_discard(self):
        if not self.model or not self.model.drafts:
            return True
        try:
            if not self.model.changes():
                return True
        except ValueError:
            pass
        return messagebox.askyesno("Discard drafts?", "Discard unsaved or invalid drafts?", parent=self, default="no")

    def browse(self):
        folder = game_save_folder()
        location = {"initialdir": str(folder)} if folder.is_dir() else {}
        path = filedialog.askopenfilename(parent=self, title="Open Apocalypter save",
                                          filetypes=[("Apocalypter saves", "*.es3"), ("All files", "*.*")],
                                          **location)
        if path:
            self.open_path(Path(path))

    def transfer_onedrive(self, *, importing):
        if self.pending_autosave:
            self.after_cancel(self.pending_autosave)
            self.pending_autosave = None
        if self.uncommitted or (self.model and self.model.drafts):
            self.error("Unsaved edits", "Save or reset all drafts before transferring saves.")
            return
        try:
            if not ONEDRIVE_SAVES.parents[2].is_dir():
                raise OSError("D:\\OneDrive was not found. Set up OneDrive at that location before transferring saves.")
            local = self.storage.source.path.parent if self.storage.source else game_save_folder()
            if not local.is_dir():
                selected = filedialog.askdirectory(
                    parent=self, title="Choose this computer's Apocalypter save folder")
                if not selected:
                    return
                local = Path(selected)
            source, destination = (ONEDRIVE_SAVES, local) if importing else (local, ONEDRIVE_SAVES)
            plan = prepare_transfer(source, destination, export=not importing)
            overwritten = {entry.name.casefold() for entry in plan.existing}
            count = sum(entry.name.casefold() in overwritten for entry in plan.files)
            if not messagebox.askyesno(
                    "Confirm save import" if importing else "Confirm save export",
                    f"Copy the newest save ({plan.files[0].name}) and SaveSettings.es3?\n\n"
                    f"From: {source}\nTo: {destination}\n\n"
                    f"{count} existing files will be overwritten"
                    + (" after verified backups, even if editor backups are disabled. " if importing
                       else " in OneDrive without creating backups there. ")
                    + "Other files are not copied or deleted.\n"
                    "Keep the game closed on both computers. Wait for OneDrive to finish syncing.",
                    parent=self, default="no"):
                return
            # An import may partially replace files. Never retain a stale editable baseline.
            if importing:
                self.model = None
                self.storage.source = None
                self.path_var.set("")
                self.uncommitted.clear()
                self._render_task()
            transferred = transfer_saves(plan, confirmed=True)
            self.status_var.set(
                f"{'Imported' if importing else 'Exported'} {transferred} save files to {destination}. "
                + ("Use Browse or Load newest to open an imported slot. " if importing else "")
                + "Wait for OneDrive sync; other files were not copied or deleted.")
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
            self.error("Save transfer failed", exc)

    def load_latest(self):
        folder = game_save_folder()
        if not folder.is_dir():
            self.status_var.set("No Apocalypter save folder found. Choose a file manually.")
            return
        newest = newest_save_slot(folder)
        if newest is None:
            self.status_var.set("No SaveGameN.es3 or Wild Wasteland saves found. Choose a file manually.")
            return
        self.open_path(newest)

    def open_path(self, path):
        if not self._can_discard():
            return
        previous_source = self.storage.source
        previous_model = self.model
        previous_settings = self.settings
        previous_path = self.path_var.get()
        try:
            with self._busy(f"Opening {Path(path).name}..."):
                source = self.storage.open(Path(path))
                model = EditorModel.from_source(source)
            settings = self.storage.settings()
            if self.pending_autosave:
                self.after_cancel(self.pending_autosave)
                self.pending_autosave = None
            self.model = model
            self.uncommitted.clear()
            self.path_var.set(str(source.path))
            self.settings = settings
            self.limit_var.set(str(self.settings["backupLimit"]))
            self._backup_warning()
            self.status_var.set(source.retention_warning or f"Opened {source.path.name}.")
            self.selection = None
            self._render_task()
        except (OSError, UnicodeError, ValueError) as exc:
            self.storage.source = previous_source
            self.model = previous_model
            self.settings = previous_settings
            self.path_var.set(previous_path)
            self.error("Could not open save", exc)

    def schedule_autosave(self):
        if self.pending_autosave:
            self.after_cancel(self.pending_autosave)
            self.pending_autosave = None
        if self.settings["autosave"] and not self.autosave_failed:
            self.pending_autosave = self.after(900, self._autosave)

    @contextmanager
    def _pause_autosave(self):
        # Modal dialogs run Tk timers. Keep the selected objects and drafts stable until we finish.
        pending = self.pending_autosave
        if pending:
            self.after_cancel(pending)
            self.pending_autosave = None
        try:
            yield
        finally:
            if pending and self.model.drafts:
                self.schedule_autosave()

    def _autosave(self):
        self.pending_autosave = None
        if self.settings["autosave"]:
            self.save(automatic=True)

    def save(self, automatic=False):
        if not self.model:
            self.status_var.set("Open a save first.")
            return False
        if automatic and self.uncommitted:
            self.status_var.set("Autosave paused until the active numeric edit is committed.")
            return False
        if not automatic and self.pending_autosave:
            self.after_cancel(self.pending_autosave)
            self.pending_autosave = None
        try:
            changes = self.model.changes()
        except ValueError as exc:
            if automatic:
                self.status_var.set(f"Autosave paused until the invalid draft is corrected: {exc}")
            else:
                self.error("Save failed; drafts retained", exc)
            return False
        if not changes:
            if not automatic:
                self.uncommitted.clear()
            return True
        if not automatic and not messagebox.askyesno(
                "Confirm overwrite",
                f"Close the game first. Overwrite this save with the staged changes?\n\n{self.storage.source.path}\n\n"
                + ("BACKUPS ARE DISABLED; no recovery copy will be created."
                   if self.settings["backupLimit"] == 0 else "A verified recovery backup is required."),
                parent=self, default="no"):
            return False
        try:
            with self._busy("Saving and verifying..."):
                result = self.storage.save(changes, confirmed=True, autosave=automatic)
                self.model = EditorModel.from_source(self.storage.source)
            self.uncommitted.clear()
            if any(key.startswith(es3_delete.DELETE_PREFIX) for key in changes):
                # Deleting array entries changes the indexes used by rows and map markers.
                self._render_task()
            else:
                self._sync_tree_values()
            warning = result["retentionWarning"]
            date_warning = result.get("slotDateWarning", "")
            if warning:
                self.autosave_failed = True
                status = (f"Save succeeded, but backup cleanup is incomplete: {warning} "
                          "Resolve it, then turn autosave off and on to retry.")
            else:
                status = "Autosaved changes." if automatic else "Saved changes."
            self.status_var.set(f"{status} {date_warning}" if date_warning else status)
            return True
        except (OSError, UnicodeError, ValueError) as exc:
            if automatic:
                self.autosave_failed = True
                self.status_var.set(f"Autosave stopped: {exc} Turn autosave off and on to retry.")
            else:
                self.error("Save failed; drafts retained", exc)
            return False

    def close(self):
        if not self._can_discard():
            return
        if self.pending_autosave:
            self.after_cancel(self.pending_autosave)
            self.pending_autosave = None
        self.destroy()

    def destroy(self):
        for attribute in ("pending_autosave", "pending_resize", "pending_startup"):
            handle = getattr(self, attribute, None)
            if handle:
                self.after_cancel(handle)
                setattr(self, attribute, None)
        super().destroy()

    def _opened_path(self):
        source = getattr(self.storage, "source", None)
        path = getattr(source, "path", None) or self.path_var.get()
        return Path(path) if path and Path(path).name else None

    def _state_status(self):
        if not self.model:
            return "Choose a save to begin. Saves are never changed until you save or enable autosave."
        opened = self._opened_path()
        name = opened.name if opened else "the save"
        prefix = "Autosave is paused after an error. " if self.autosave_failed else ""
        try:
            count = len(self.model.changes())
        except ValueError:
            return prefix + "An invalid draft blocks saving until it is corrected."
        if count:
            return prefix + f"{count} unsaved change{'s' if count != 1 else ''} in {name}; choose Save changes to apply."
        return prefix + f"{name[0].upper() + name[1:]} is open; no unsaved changes."

    def _task_rows(self, task):
        if task in ("Player & Supplies", "Settings"):
            player = task == "Player & Supplies"
            return (sum(field["section"] == ("player" if player else "settings") for field in self.model.fields)
                    + sum(entry.id.startswith(("Player.", "Ammo.", "global.")) == player
                          for entry in self.model.document.readonly))
        return len(self.model.document.items if task == "Saved Items" else self.model.document.vehicles)

    def _empty_task_guidance(self, task):
        """Explain an empty list and offer the file that has these values."""
        if self._task_rows(task):
            return
        opened = self._opened_path()
        shown = opened.name if opened else "This file"
        is_settings_file = opened is not None and opened.name.casefold() == "savesettings.es3"
        if task == "Settings" and not is_settings_file:
            settings = opened.with_name("SaveSettings.es3") if opened else None
            if settings is not None and settings.is_file():
                try:
                    if fingerprint(settings) is None:
                        raise ValueError("SaveSettings.es3 is not a regular single-link file.")
                    # Opening a file changes the edit target and manages backups. Preview only its fields.
                    document = inspect_document(decode_save_text(read_bounded(settings), settings.name))
                    self._settings_preview = [field for field in describe_fields(document)
                                              if field["section"] == "settings"]
                    if self._settings_preview:
                        text = ("Read-only preview of SaveSettings.es3. Your world save is still open. "
                                "Open the settings file to edit these values.")
                    else:
                        text = "SaveSettings.es3 has no supported editable settings."
                    action = ("Open SaveSettings.es3", lambda: self.open_path(settings))
                except (OSError, ValueError) as exc:
                    text = f"Cannot preview SaveSettings.es3: {exc}"
                    action = None
            else:
                text = (f"{shown} has no game settings. SaveSettings.es3 was not found next to this save; "
                        "use Browse... to choose it.")
                action = None
        elif is_settings_file and task != "Settings":
            label = {"Player & Supplies": "player values", "Vehicles": "vehicles",
                     "Saved Items": "saved items"}[task]
            text = (f"SaveSettings.es3 holds only game settings, so it has no {label}. "
                    "Open your world save to edit them.")
            action = ("Load newest save", self.load_latest)
        else:
            text = f"No {'vehicles' if task == 'Vehicles' else 'values'} were found in {shown}."
            action = None
        ttk.Label(self.detail, text=text, wraplength=320).pack(anchor="w")
        if action:
            ttk.Button(self.detail, text=action[0], style="Select.TButton",
                       command=action[1]).pack(anchor="w", pady=(10, 0))

    def show_task(self, task):
        self.active_task = task
        self._render_task()
        self.status_var.set(self._state_status())

    def _render_task(self):
        """Rebuild the current task without discarding an action's own status message."""
        task = self.active_task
        self.selection = None
        self._settings_preview = []
        self._schedule_resize()
        for child in self.task_frame.winfo_children():
            child.destroy()
        self.detail_canvas = None
        self.map_canvas = None
        self.map_draw = None
        self.scaled_trees = []
        frame = self.task_frame
        frame.configure(style="Task.TFrame")
        self._apply_task_theme()
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)
        ttk.Label(frame, text=task, style="Task.TLabel", font="TkHeadingFont").grid(row=0, column=0, sticky="w")
        notes = {
            "Player & Supplies": "Edit verified player values. Maximize sets Health to 100, Armor to 250, Hunger, Fatigue and Sanity to 0, and leaves plates and unverified capacities unchanged.",
            "Vehicles": "Deleting a vehicle removes its parts and cargo. Mark it as owned to protect the whole group.",
            "Saved Items": "Deleting an attached item removes its entire group. Mark it as owned to protect the group.",
            "Item Map": "Read-only world X/Z positions, not the in-game map. Unresolved positions are not plotted.",
            "World Cleanup": "Delete corpses and loose items away from the player to reduce clutter. "
                             "Anything near the player, attached, carried, referenced or used by mods is protected.",
            "Settings": "Game settings are stored in SaveSettings.es3. Only the file shown above can be edited.",
            "Mod Manager": "Install BepInEx mods from zip files, verify installed files and remove mods with backup restore.",
        }
        ttk.Label(frame, text=notes[task], style="TaskMuted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 6))
        if task == "Mod Manager":
            self._mods_view(frame)
            return
        if not self.model:
            ttk.Label(frame, text="Open a save file to inspect its supported values.", style="Task.TLabel").grid(row=2, column=0, sticky="nw", pady=24)
            return
        content = ttk.Frame(frame)
        content.grid(row=2, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=1)
        if task == "Item Map":
            content.bind("<Configure>", self._resize_map_shell)
            self._map_view(content)
            return
        if task == "World Cleanup":
            self._cleanup_view(content)
            return
        toolbar = ttk.Frame(content)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(toolbar, text="Search").pack(side="left")
        self.filter_var.set("")
        search = ttk.Entry(toolbar, textvariable=self.filter_var, width=24)
        search.pack(side="left", padx=5)
        if task in ("Vehicles", "Saved Items"):
            ToolTip(search, "Search for Owned to show only the objects you marked as owned.")
        if task in ("Player & Supplies", "Saved Items"):
            ttk.Button(toolbar, text="Maximize All", style="Bulk.TButton",
                       command=self._maximize).pack(side="left", padx=5)
        if task == "Saved Items":
            ttk.Checkbutton(toolbar, text="Group by location", variable=self.group_items,
                            command=self._refresh_tree).pack(side="left", padx=5)
            ttk.Checkbutton(toolbar, text="Editable only", variable=self.editable_only,
                            command=self.set_editable_only).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Expand", command=lambda: self._expand(True)).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Collapse", command=lambda: self._expand(False)).pack(side="left", padx=2)
        if task == "Vehicles":
            ttk.Button(toolbar, text="Repair & Top Off All", style="Bulk.TButton",
                       command=lambda: self._vehicle_action(None, "both")).pack(side="left", padx=5)
            ttk.Button(toolbar, text="Repair selected", style="Select.TButton",
                       command=lambda: self._vehicle_action(self.selection, "repair")).pack(side="left", padx=5)
            ttk.Button(toolbar, text="Top off selected", style="Select.TButton",
                       command=lambda: self._vehicle_action(self.selection, "topoff")).pack(side="left", padx=5)
        paned = ttk.Panedwindow(content, orient="horizontal")
        paned.grid(row=1, column=0, sticky="nsew")
        left, right = ttk.Frame(paned), ttk.Frame(paned, padding=(12, 0))
        paned.add(left, weight=3)
        paned.add(right, weight=2)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, columns=("value", "location"), show="tree headings", selectmode="browse")
        notes_title = "Source/Notes" if task in ("Vehicles", "Saved Items") else "Location / notes"
        self.tree_titles = {"#0": "Name", "value": "Value", "location": notes_title}
        for column, title in self.tree_titles.items():
            self.tree.heading(column, text=title, command=lambda c=column: self._sort(c))
        self.tree.column("#0", minwidth=140, width=260, stretch=True)
        self.tree.column("value", minwidth=80, width=110, stretch=False)
        self.tree.column("location", minwidth=120, width=260, stretch=True)
        self._register_tree(self.tree, (("#0", 140, 260), ("value", 80, 110), ("location", 120, 260)))
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(left, orient="horizontal", command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.bind("<<TreeviewSelect>>", self._selected)
        tip = ToolTip(self.tree, "")
        hovered = {"row": None}
        def hover(event):
            row = self.tree.identify_row(event.y)
            if row == hovered["row"]:
                return
            tip.hide()
            hovered["row"] = row
            if row.startswith("field|"):
                tip.text = self.model.by_id[row.removeprefix("field|")]["help"]
            elif row:
                details = self.tree.item(row)
                tip.text = " - ".join(str(part) for part in (details["text"], *details["values"]) if part)
            else:
                tip.text = ""
            if tip.text:
                tip.schedule()
        self.tree.bind("<Motion>", hover, add=True)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        detail_canvas = tk.Canvas(right, highlightthickness=0, background=self.colors["canvas"])
        self.detail_canvas = detail_canvas
        detail_canvas.grid(row=0, column=0, sticky="nsew")
        detail_scroll = ttk.Scrollbar(right, orient="vertical", command=detail_canvas.yview)
        detail_scroll.grid(row=0, column=1, sticky="ns")
        detail_canvas.configure(yscrollcommand=detail_scroll.set)
        self.detail = ttk.Frame(detail_canvas)
        detail_window = detail_canvas.create_window(0, 0, window=self.detail, anchor="nw")
        self.detail.bind("<Configure>", lambda _event: detail_canvas.configure(scrollregion=detail_canvas.bbox("all")))
        detail_canvas.bind("<Configure>", lambda event: detail_canvas.itemconfigure(detail_window, width=event.width))
        detail_canvas.bind("<MouseWheel>", lambda event: detail_canvas.yview_scroll(-int(event.delta / 120), "units"))
        self._empty_task_guidance(task)
        self._refresh_tree()
        search.bind("<KeyRelease>", lambda _event: self._refresh_tree())

    def _mods_view(self, frame):
        if getattr(self, "mod_game_dir", None) is None:
            self.mod_game_dir = mod_manager.find_game_dir()
        content = ttk.Frame(frame)
        content.grid(row=2, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(2, weight=1)
        folder_var = tk.StringVar()
        loader_var = tk.StringVar()
        toolbar = ttk.Frame(content)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(toolbar, text="Game folder:").pack(side="left")
        ttk.Label(toolbar, textvariable=folder_var).pack(side="left", padx=5)
        actions = ttk.Frame(content)
        actions.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        tree = ttk.Treeview(content, columns=("version", "status", "files", "installed"),
                            show="tree headings", selectmode="browse")
        self.mod_tree = tree
        for column, title, minimum, width in (("#0", "Mod", 160, 280), ("version", "Version", 70, 90),
                                              ("status", "Status", 90, 120), ("files", "Files", 50, 60),
                                              ("installed", "Installed", 120, 160)):
            tree.heading(column, text=title)
            tree.column(column, minwidth=minimum, width=width, stretch=column in ("#0", "installed"))
        self._register_tree(tree, (("#0", 160, 280), ("version", 70, 90), ("status", 90, 120),
                                   ("files", 50, 60), ("installed", 120, 160)))
        tree.grid(row=2, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(content, orient="vertical", command=tree.yview)
        scroll.grid(row=2, column=1, sticky="ns")
        tree.configure(yscrollcommand=scroll.set)
        details = ttk.Label(content, style="Task.TLabel", justify="left", anchor="w")
        details.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Label(content, textvariable=loader_var, style="TaskMuted.TLabel").grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        rows = {}

        def refresh():
            tree.delete(*tree.get_children())
            rows.clear()
            details.configure(text="")
            game = self.mod_game_dir
            folder_var.set(str(game) if game else "Not found - choose the Apocalypter install folder.")
            if not game:
                loader_var.set("")
                return
            try:
                entries = mod_manager.status(game)
            except (OSError, ValueError) as exc:
                loader_var.set(f"Could not read mod tracking: {exc}")
                return
            for entry in entries:
                item = tree.insert("", "end", text=entry["name"], values=(
                    entry["version"], entry["status"], entry["files"], entry["installed"].replace("T", " ")))
                rows[item] = entry
            loader = (Path(game) / mod_manager.LOADER_MARKER).is_file()
            first_run = (Path(game) / "BepInEx" / "LogOutput.log").is_file()
            loader_var.set("BepInEx loader not installed - install the BepInEx zip first." if not loader else
                           "BepInEx installed. Start the game once to let it generate its config and log."
                           if not first_run else "BepInEx installed and has run at least once.")
            self.status_var.set(f"{sum(entry['tracked'] for entry in entries)} tracked mod(s) in {game}.")

        def selected(_event=None):
            entry = rows.get(tree.focus())
            if not entry:
                details.configure(text="")
                return
            lines = [f"Archive: {entry['archive']}" if entry["archive"] else "Not installed by this editor."]
            lines += [f"Missing: {path}" for path in entry["missing"][:3]]
            lines += [f"Changed: {path}" for path in entry["changed"][:3]]
            lines += [f"Backup of replaced file: {path}" for path in entry["backups"][:3]]
            details.configure(text="\n".join(lines))

        def choose_folder():
            selected_dir = filedialog.askdirectory(parent=self, title="Choose the Apocalypter install folder")
            if not selected_dir:
                return
            if not (Path(selected_dir) / mod_manager.GAME_EXE).is_file():
                self.error("Mod Manager", f"{mod_manager.GAME_EXE} was not found in {selected_dir}.")
                return
            self.mod_game_dir = Path(selected_dir)
            refresh()

        def install_zip(paths=None):
            game = self.mod_game_dir
            if not game:
                self.error("Mod Manager", "Choose the Apocalypter install folder first.")
                return
            paths = paths or filedialog.askopenfilenames(parent=self, title="Choose mod zip files",
                                                         filetypes=(("Zip archives", "*.zip"),))
            def loader_first(path):
                try:
                    return not mod_manager.describe_archive(Path(path))["loader"]
                except ValueError:
                    return True
            ordered = sorted(paths, key=loader_first)
            installed = []
            for path in ordered:
                try:
                    plan = mod_manager.plan_install(game, Path(path))
                    notes = []
                    if plan["backups"]:
                        notes.append("These existing files will be backed up and replaced:\n  "
                                     + "\n  ".join(plan["backups"]))
                    if plan["replaces"]:
                        notes.append("An installed copy of this mod will be replaced.")
                    if plan["skipped"]:
                        notes.append("Not copied (root documentation): " + ", ".join(plan["skipped"]))
                    if plan["needs_loader"] and not installed:
                        notes.append("BepInEx is not installed yet, so this mod will not load until it is.")
                    if notes and not messagebox.askyesno(
                            "Install mod", f'Install {plan["name"]} {plan["version"]}?\n\n' + "\n\n".join(notes),
                            parent=self):
                        continue
                    mod_manager.install(game, Path(path))
                    installed.append(plan["name"])
                except (OSError, ValueError) as exc:
                    self.error("Mod install failed", f"{Path(path).name}: {exc}")
            refresh()
            if installed:
                self.status_var.set("Installed: " + ", ".join(installed))

        def remove():
            entry = rows.get(tree.focus())
            if not entry or not entry["tracked"]:
                self.error("Mod Manager", "Select a mod installed by this editor to remove it.")
                return
            if not messagebox.askyesno("Remove mod", f'Remove {entry["name"]}? Files it replaced are restored '
                                       "from backup; files changed since install are left in place.", parent=self):
                return
            try:
                problems = mod_manager.uninstall(self.mod_game_dir, entry["key"])
            except (OSError, ValueError) as exc:
                self.error("Mod removal failed", exc)
                return
            refresh()
            if problems:
                messagebox.showwarning("Mod removed with warnings", "\n".join(problems), parent=self)
            self.status_var.set(f'Removed {entry["name"]}.')

        self.mod_install = install_zip
        self.mod_refresh = refresh
        ttk.Button(toolbar, text="Change...", command=choose_folder).pack(side="left", padx=5)
        ttk.Button(actions, text="Install mod zip...", style="Select.TButton", command=install_zip).pack(side="left")
        ttk.Button(actions, text="Remove selected", command=remove).pack(side="left", padx=5)
        ttk.Button(actions, text="Verify / Refresh", command=refresh).pack(side="left", padx=5)
        tree.bind("<<TreeviewSelect>>", selected)
        refresh()

    def _apply_task_theme(self):
        weight = {"Player & Supplies": 0.02, "Vehicles": 0.06, "Saved Items": 0.10,
                  "Item Map": 0.14, "World Cleanup": 0.06, "Settings": 0.04, "Mod Manager": 0.08}[self.active_task]
        base, accent = self.colors.get("surface", "#f7f3e5"), self.colors.get("accent", "#883b22")
        tint = "#" + "".join(f"{round(int(base[i:i+2], 16) * (1-weight) + int(accent[i:i+2], 16) * weight):02x}"
                              for i in (1, 3, 5))
        style = ttk.Style(self)
        style.configure("Task.TFrame", background=tint)
        style.configure("Task.TLabel", background=tint, foreground=self.colors.get("ink", "#292d22"))
        style.configure("TaskMuted.TLabel", background=tint, foreground=self.colors.get("muted", "#4e5543"))

    def _sort(self, column):
        previous, reverse = self.tree_sorts.get(self.active_task, (None, False))
        self.tree_sorts[self.active_task] = column, previous == column and not reverse
        self._apply_tree_sort()

    def _apply_tree_sort(self):
        if self.active_task not in self.tree_sorts:
            return
        column, reverse = self.tree_sorts[self.active_task]
        for key, title in self.tree_titles.items():
            suffix = (" \u25bc" if reverse else " \u25b2") if key == column else ""
            self.tree.heading(key, text=title + suffix)

        def order(row):
            if column == "#0" or (column == "location" and self.active_task == "Saved Items"
                                  and self.tree.get_children(row)):
                return str(self.tree.item(row, "text")).casefold()
            value = self.tree.set(row, column)
            if column == "value" and self.active_task in ("Vehicles", "Saved Items"):
                return int(value) if value != "" else 0
            return str(value).casefold()

        def sort_children(parent):
            entries = list(self.tree.get_children(parent))
            entries.sort(key=order, reverse=reverse)
            for index, item in enumerate(entries):
                self.tree.move(item, parent, index)
                if self.tree.get_children(item):
                    sort_children(item)
        sort_children("")

    def _expand(self, opened):
        def visit(parent):
            for child in self.tree.get_children(parent):
                self.tree.item(child, open=opened)
                visit(child)
        visit("")

    def _object_note(self, ref):
        if self.model.marked_for_deletion(ref):
            return "Marked for deletion"
        if self.model.is_owned(ref):
            return "Owned"
        owner = self.model.deletion_lock(ref)
        return f"Locked by {owner}" if owner else ""

    def _matches_object(self, query, ref, *fields):
        if query == "owned":
            return self.model.is_owned(ref)
        return not query or any(query in text.casefold() for text in fields)

    def _refresh_tree(self):
        selected = self.tree.selection()
        collapsed = {self.tree.item(row, "text") for row in self.tree.get_children()
                     if self.active_task == "Saved Items" and self.tree.get_children(row)
                     and not self.tree.item(row, "open")}
        self.tree.delete(*self.tree.get_children())
        query = self.filter_var.get().casefold().strip()
        groups = {}
        def group(name):
            if name not in groups:
                groups[name] = self.tree.insert("", "end", text=name, open=name not in collapsed)
            return groups[name]
        if self.active_task in ("Player & Supplies", "Settings"):
            section = "player" if self.active_task == "Player & Supplies" else "settings"
            for field in self._settings_preview or self.model.fields:
                if field["section"] != section or query and query not in (field["label"] + field["id"]).casefold():
                    continue
                if self._settings_preview:
                    self.tree.insert(group(field["group"]), "end", iid="preview|" + field["id"],
                                     text=field["label"], values=(field["value"], "Read-only preview"))
                    continue
                state = self.model.read(field)
                value = self.model.drafts.get(field["id"], field["value"]) if state["invalid"] else state["value"]
                self.tree.insert(group(field["group"]), "end", iid="field|" + field["id"],
                                 text=field["label"], values=(value, "Invalid draft" if state["invalid"] else ""))
            for field in self.model.document.readonly:
                if (field.id.startswith(("Player.", "Ammo.", "global.")) == (section == "player")
                        and (not query or query in field.id.casefold())):
                    self.tree.insert(group("Read-only"), "end", iid="readonly|" + field.id,
                                     text=field.id, values=(field.value, "Preserved unchanged"))
        elif self.active_task == "Saved Items":
            for item in self.model.document.items:
                if self.editable_only.get() and not item.fields:
                    continue
                ref = item.object.ref
                note = self._object_note(ref)
                if not self._matches_object(query, ref, item.object.name, item.location, str(ref), note):
                    continue
                parent = group(item.location) if self.group_items.get() else ""
                prefix = note + " | " if note else ""
                self.tree.insert(parent, "end", iid="item|" + item.id,
                                 text=item.object.name, values=(len(item.fields), prefix + item.location))
        else:
            for vehicle in self.model.document.vehicles:
                note = self._object_note(vehicle.ref)
                if not self._matches_object(query, vehicle.ref, vehicle.name, note):
                    continue
                notes = [note] if note else []
                self.tree.insert("", "end", iid="vehicle|" + vehicle.id, text=vehicle.name,
                                 values=(len(vehicle.fields), "; ".join(notes + vehicle.warnings)))
        self._apply_tree_sort()
        if selected:
            if self.tree.exists(selected[0]):
                self.tree.selection_set(selected[0])
                self.tree.focus(selected[0])
                self.tree.see(selected[0])
            self._selected()

    def _sync_tree_values(self):
        if self.active_task == "Item Map" or not hasattr(self, "tree") or not self.tree.winfo_exists():
            return
        for field in self.model.fields:
            identifier = "field|" + field["id"]
            if self.tree.exists(identifier):
                self.tree.item(identifier, values=(field["value"], ""))

    def _selected(self, _event=None):
        selected = self.tree.selection()
        kind, separator, identifier = (selected[0] if selected else "").partition("|")
        if not separator or kind == "preview":
            if self.active_task in ("Saved Items", "Vehicles") and self.selection is not None:
                self.selection = None
                for child in self.detail.winfo_children():
                    child.destroy()
            return
        self.selection = identifier
        for child in self.detail.winfo_children():
            child.destroy()
        if kind == "field":
            self._field_editor(self.detail, self.model.by_id[identifier])
        elif kind == "readonly":
            scalar = next(entry for entry in self.model.document.readonly if entry.id == identifier)
            reason = getattr(scalar, "reason", "The saved value is outside verified editor bounds and is preserved unchanged.")
            ttk.Label(self.detail, text=identifier, font="TkHeadingFont", wraplength=320).pack(anchor="w")
            ttk.Label(self.detail, text=f"Saved value: {scalar.value}\n\n{reason}", wraplength=320).pack(anchor="w", pady=6)
        elif kind == "item":
            item = next(item for item in self.model.document.items if item.id == identifier)
            ttk.Label(self.detail, text=item.object.name, font="TkHeadingFont", wraplength=320).pack(anchor="w")
            ttk.Label(self.detail, text=item.location, wraplength=320).pack(anchor="w", pady=(4, 8))
            obj = item.object
            if self._delete_control(obj.ref):
                return
            active = at(obj.object, "active")
            tag = at(obj.object, "tag")
            prefab = at(obj.object, "es3Prefab", "prefabId")
            position = self.model.document.world._vector(at(obj.transform, "localPosition"), ("x", "y", "z"))
            parent = (obj.parent_ref if obj.parent_state == "linked"
                      else "World root" if obj.parent_state == "root" else "Unresolved")
            if obj.parent_state == "root" and obj.ref in self.model.document.world.quick_slots:
                parent = "World root (temporary Apocapocket save position)"
            details = [f"Reference: {obj.ref if isinstance(obj.ref, str) else 'Unresolved'}",
                       f"Transform: {obj.transform_id if isinstance(obj.transform_id, str) else 'Unresolved'}",
                       f"Parent: {parent}",
                       "Local position: " + (", ".join(str(position[axis]) for axis in ("x", "y", "z"))
                                             if position is not None else "Unresolved")]
            if active is not None and active.kind == "boolean":
                details.append(f"Active: {'Yes' if active.value else 'No'}")
            if tag is not None and tag.kind == "string":
                details.append(f"Tag: {tag.value}")
            if prefab is not None and prefab.kind == "string":
                details.append(f"Prefab: {prefab.value}")
            if item.liquid_source:
                details.append(f"Liquid capacity source: {item.liquid_source}")
            ttk.Label(self.detail, text="\n".join(details), wraplength=320, justify="left").pack(anchor="w", pady=(0, 8))
            for scalar in item.fields:
                self._field_editor(self.detail, self.model.by_id[scalar.id])
            for note in item.warnings:
                ttk.Label(self.detail, text=note, wraplength=320).pack(anchor="w", pady=3)
            for value in item.readonly:
                ttk.Label(self.detail, text=f'{value["name"]}: {value["value"]} - {value["reason"]}',
                          wraplength=320).pack(anchor="w", pady=3)
            if not item.fields and not item.readonly and not item.warnings:
                ttk.Label(self.detail, text="No verified editable values.", wraplength=320).pack(anchor="w")
            reason = self.model.move_reason(item)
            staged = self.model.staged_move(item)
            move = ttk.Button(self.detail, text="Move near player",
                              command=lambda: self._move_near_player(item, reopen="Saved Items"))
            move.pack(anchor="w", pady=(8, 2))
            if reason or staged:
                move.state(["disabled"])
            ttk.Label(self.detail, wraplength=320, text=(
                "Move near player is staged; save to apply." if staged
                else f"Move near player unavailable: {reason}" if reason
                else "Moves this existing loose item next to the saved player. Nothing is created.")).pack(anchor="w")
        elif kind == "vehicle":
            vehicle = next(vehicle for vehicle in self.model.document.vehicles if vehicle.id == identifier)
            ttk.Label(self.detail, text=vehicle.name, font="TkHeadingFont", wraplength=320).pack(anchor="w")
            if self._delete_control(vehicle.ref):
                return
            for scalar in vehicle.fields:
                self._field_editor(self.detail, self.model.by_id[scalar.id])
            for note in vehicle.warnings:
                ttk.Label(self.detail, text=note, wraplength=320).pack(anchor="w", pady=3)

    def _field_editor(self, parent, field):
        box = ttk.Frame(parent)
        box.pack(fill="x", pady=5)
        label = ttk.Label(box, text=field["label"], wraplength=300)
        label.pack(anchor="w")
        ToolTip(label, field["help"])
        current = self.model.drafts.get(field["id"], field["value"])
        variable = tk.BooleanVar(value=current) if field["type"] == "bool" else tk.StringVar(value=str(current))
        if field["type"] == "bool":
            widget = ttk.Checkbutton(box, text="Enabled", variable=variable)
        else:
            widget = ttk.Entry(box, textvariable=variable)
        widget.pack(fill="x")
        ToolTip(widget, field["help"])
        error = ttk.Label(box, style="Danger.TLabel", wraplength=300,
                          text=self.model.read(field).get("error", ""))
        error.pack(anchor="w")
        def changed(*_args):
            self.model.stage(field["id"], variable.get())
            state = self.model.read(field)
            error.configure(text=state.get("error", ""))
            self.status_var.set("Invalid draft; saving is blocked." if state["invalid"] else "Changes staged.")
            if field["type"] == "bool" and not state["invalid"]:
                self.schedule_autosave()
            elif field["type"] != "bool":
                self.uncommitted.add(field["id"])
        variable.trace_add("write", changed)
        if field["type"] != "bool":
            def commit(_event):
                if not self.model.read(field)["invalid"]:
                    self.uncommitted.discard(field["id"])
                    self.schedule_autosave()
            widget.bind("<FocusOut>", commit)
            widget.bind("<Return>", commit)

    def _cleanup_view(self, parent):
        if self.model._delete_planner is None:
            with self._busy("Checking world objects for World Cleanup..."):
                self.model.delete_planner
        bar = ttk.Frame(parent)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        kind_var = tk.StringVar(value="Corpses")
        protected_var = tk.BooleanVar(value=False)
        ttk.Label(bar, text="Show").pack(side="left")
        kinds = ttk.Combobox(bar, textvariable=kind_var, state="readonly", width=12,
                             values=("Corpses", "Items", "Vehicles", "All", "Owned"))
        kinds.pack(side="left", padx=5)
        ttk.Checkbutton(bar, text="Include protected", variable=protected_var,
                        command=lambda: refresh()).pack(side="left", padx=5)
        radius_var = tk.StringVar(value=f"{self.model.delete_planner.radius:g}")
        ttk.Label(bar, text="Keep everything within").pack(side="left", padx=(12, 0))
        radius_box = ttk.Spinbox(bar, textvariable=radius_var, width=6, increment=25,
                                 from_=es3_delete.MIN_RADIUS, to=es3_delete.MAX_RADIUS)
        radius_box.pack(side="left", padx=5)
        ttk.Label(bar, text="units of the player (horizontal X/Z)").pack(side="left")
        filter_var = tk.StringVar()
        filter_bar = ttk.Frame(parent)
        filter_bar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(filter_bar, text="Filter").pack(side="left")
        filter_box = ttk.Entry(filter_bar, textvariable=filter_var, width=40)
        filter_box.pack(side="left", padx=5)
        ttk.Label(filter_bar, text="Search name, kind or reason. Status: Owned, Protected, Blocked, Marked or Can delete.",
                  style="TaskMuted.TLabel").pack(side="left")

        def apply_radius(_event=None):
            # Spinbox increments run at idle, possibly after navigation destroyed this task.
            if not radius_box.winfo_exists():
                return
            try:
                radius = float(radius_var.get())
                if radius == self.model.delete_planner.radius:
                    return
                before = len(self.model.staged_deletes())
                self.model.set_delete_radius(radius)
            except ValueError:
                radius_var.set(f"{self.model.delete_planner.radius:g}")
                self.error("Invalid radius", f"Enter {es3_delete.MIN_RADIUS:g} to {es3_delete.MAX_RADIUS:g} world units. "
                           "Closer objects require a manual override.")
                return
            dropped = before - len(self.model.staged_deletes())
            self.status_var.set(f"Protection radius set to {self.model.delete_planner.radius:g} units."
                                + (f" {dropped} marked object(s) inside it were unmarked." if dropped else ""))
            refresh()

        radius_box.bind("<Return>", apply_radius)
        radius_box.bind("<FocusOut>", apply_radius)
        radius_box.bind("<<Increment>>", lambda _e: self.after_idle(apply_radius))
        radius_box.bind("<<Decrement>>", lambda _e: self.after_idle(apply_radius))
        tree = ttk.Treeview(parent, columns=("kind", "distance", "status"), show="tree headings",
                            selectmode="extended")
        titles = {"#0": "Object", "kind": "Kind", "distance": "From player", "status": "Status"}
        sort_state = {"column": "#0", "reverse": False}

        def sort_by(column):
            if sort_state["column"] == column:
                sort_state["reverse"] = not sort_state["reverse"]
            else:
                sort_state.update(column=column, reverse=False)
            refresh()

        for column, title in titles.items():
            tree.heading(column, text=title, command=lambda c=column: sort_by(c))
        tree.column("distance", anchor="e")
        self._register_tree(tree, (("#0", 140, 280), ("kind", 60, 80), ("distance", 80, 100),
                                   ("status", 180, 520)))
        tree.grid(row=2, column=0, sticky="nsew")
        summary = tk.StringVar()
        ttk.Label(parent, textvariable=summary, wraplength=950).grid(row=3, column=0, sticky="w", pady=(6, 0))
        actions = ttk.Frame(parent)
        actions.grid(row=4, column=0, sticky="w", pady=(6, 0))
        wanted = {"Corpses": "corpse", "Items": "item", "Vehicles": "vehicle"}

        def refresh():
            planner = self.model.delete_planner
            marked = self.model.staged_deletes()
            selected = set(tree.selection())
            focus = tree.focus()
            tree.delete(*tree.get_children())
            needle = filter_var.get().strip().casefold()
            status_filter = "marked" if needle == "marked for deletion" else needle
            kind = wanted.get(kind_var.get())
            only_owned = kind_var.get() == "Owned" or status_filter == "owned"
            shown = 0
            rows = []
            for ref, candidate in planner.candidates.items():
                if kind and candidate.kind != kind:
                    continue
                is_marked = self.model.marked_for_deletion(ref)
                if only_owned:
                    if not self.model.is_owned(ref):
                        continue
                elif candidate.reason and not protected_var.get() and not is_marked:
                    continue
                if is_marked:
                    category = "Marked"
                    detail = " for deletion"
                    if self.model.drafts.get(f"delete:{candidate.root_ref}") == "override":
                        detail += " (protection overridden)"
                elif candidate.hard:
                    label = " (Owned)" if self.model.is_owned(ref) else ""
                    category, detail = "Blocked", f"{label}: {candidate.hard}"
                elif candidate.reason:
                    category, detail = "Protected", f" (select it to override): {candidate.reason}"
                else:
                    category, detail = "Can delete", ""
                status = category + detail
                if status_filter in ("protected", "blocked", "marked", "can delete"):
                    if status_filter != category.casefold():
                        continue
                elif (needle and needle != "owned"
                      and needle not in f"{candidate.obj.name}\n{candidate.kind}\n{status}".casefold()):
                    continue
                rows.append((ref, candidate.obj.name, candidate.kind,
                             self.model.delete_planner.distance(candidate.obj), status))
            column, reverse = sort_state["column"], sort_state["reverse"]
            index = {"#0": 1, "kind": 2, "distance": 3, "status": 4}[column]
            known = [r for r in rows if r[index] is not None]
            known.sort(key=lambda r: (r[index] if index == 3 else str(r[index]).casefold(), r[1].casefold()),
                       reverse=reverse)
            for ref, name, kind, units, status in known + [r for r in rows if r[index] is None]:
                tree.insert("", "end", iid=ref, text=name,
                            values=(kind, "" if units is None else f"{units:.0f}", status))
                shown += 1
            for col, title in titles.items():
                tree.heading(col, text=title + ((" \u25bc" if reverse else " \u25b2") if col == column else ""))
            tree.selection_set([ref for ref in selected if tree.exists(ref)])
            if focus and tree.exists(focus):
                tree.focus(focus)
                tree.see(focus)
            deletable = sum(1 for c in planner.candidates.values() if not c.reason)
            where = ("The saved player position is unresolved, so nothing can be deleted. " if planner.player is None
                     else f"Objects within {planner.radius:g} units (horizontal X/Z) of the player are protected. ")
            overridable = sum(1 for c in planner.candidates.values() if c.overridable)
            summary.set(f"{shown} shown. {deletable} objects can be deleted; {overridable} protected objects can be "
                        f"deleted by selecting them (Ctrl/Shift-click or Ctrl+A, with a warning); {len(marked)} marked. "
                        + where +
                        "Vehicles and attached parts are deleted as a whole group. Marked objects are removed "
                        "only when you save; Blocked objects are never deleted.")

        def mark(refs, allow_override):
            if self._mark_deletions(refs, allow_override=allow_override):
                refresh()

        def unmark():
            self._unmark_deletions(tree.selection())
            refresh()

        enabled = es3_delete.CLEANUP_WRITES_ENABLED
        state = "normal" if enabled else "disabled"
        ttk.Button(actions, text="Delete selected...", style="Select.TButton", state=state,
                   command=lambda: mark(tree.selection(), True)).pack(side="left")
        ttk.Button(actions, text="Delete all shown...", style="Bulk.TButton", state=state,
                   command=lambda: mark(tree.get_children(), False)).pack(side="left", padx=5)
        cancel_delete = ttk.Button(actions, text="Unmark selected", command=unmark)
        cancel_delete.pack(side="left", padx=5)
        ToolTip(cancel_delete, "Cancel pending deletions only. This never removes Owned marks.")
        ttk.Separator(actions, orient="vertical").pack(side="left", fill="y", padx=8)
        mark_owned = ttk.Button(actions, text="Mark as owned", state="disabled",
                                command=lambda: self._change_owned(tree.selection(), True, refresh))
        mark_owned.pack(side="left", padx=5)
        ToolTip(mark_owned, "Save deletion protection in this editor. Find your marks under Show > Owned.")
        remove_owned = ttk.Button(actions, text="Remove owned mark...", state="disabled",
                                  command=lambda: self._change_owned(tree.selection(), False, refresh))
        remove_owned.pack(side="left", padx=5)

        def ownership_actions(_event):
            refs = tree.selection()
            can_mark = any(self.model.can_mark_owned(r) and not self.model.is_owned(r) for r in refs)
            mark_owned.state(["!disabled"] if can_mark else ["disabled"])
            remove_owned.state(["!disabled"] if any(self.model.is_owned(r) for r in refs) else ["disabled"])

        tree.bind("<<TreeviewSelect>>", ownership_actions)
        if not enabled:
            ttk.Label(actions, text=es3_delete.CLEANUP_DISABLED_REASON, wraplength=700,
                      style="TaskMuted.TLabel").pack(side="left", padx=10)
        kinds.bind("<<ComboboxSelected>>", lambda _e: refresh())
        filter_var.trace_add("write", lambda *_: refresh())

        def select_all(_event=None):
            tree.selection_set(tree.get_children())
            return "break"

        tree.bind("<Control-a>", select_all)
        self._cleanup_select_all = select_all
        tree.bind("<Control-A>", select_all)
        parent.rowconfigure(2, weight=1)
        refresh()

    def _change_owned(self, refs, mark, refresh):
        targets = [r for r in refs if self.model.is_owned(r) != mark]
        valid = [r for r in targets if self.model.can_mark_owned(r)]
        if not valid:
            self.status_var.set("Select objects with unique saved identities to change their Owned marks.")
            return
        with self._pause_autosave():
            keys = self.model.ownership_keys(valid)
            if not mark:
                names = sorted(name for _, name in keys)
                preview = "\n".join(names[:12]) + (f"\n...and {len(names) - 12} more" if len(names) > 12 else "")
                if not messagebox.askyesno(
                        "Remove Owned marks?",
                        f"Remove deletion protection for {len(keys)} object(s) in all matching saves?\n\n{preview}"
                        "\n\nNothing will be deleted. Other Owned marks and safety checks still apply.",
                        parent=self, default="no"):
                    return
            try:
                owned = self.storage.update_owned(keys, mark)
            except (OSError, ValueError) as exc:
                message = str(exc)
                if mark and any(self.model.marked_for_deletion(r) for r in valid):
                    self.model.unstage_deletes(valid)
                    refresh()
                    message += "\nPending deletions of the selected groups were canceled for safety."
                self.error("Owned marks not saved", message)
                return
            dropped = self.model.set_owned(owned)
            refresh()
            status = (f"Marked {len(keys)} object(s) as Owned. Their groups cannot be deleted."
                      if mark else f"Removed {len(keys)} Owned mark(s). Other protections still apply.")
            if dropped:
                status += f" Canceled {dropped} pending group deletion(s)."
            if len(valid) < len(targets):
                status += f" Skipped {len(targets) - len(valid)} without a unique saved identity."
            self.status_var.set(status + " Saved in the editor only.")

    def _owned_button_options(self, ref):
        return {"text": "Remove owned mark..." if self.model.is_owned(ref) else "Mark as owned",
                "state": "normal" if self.model.can_mark_owned(ref) else "disabled"}

    def _delete_button_state(self, ref):
        if (not es3_delete.CLEANUP_WRITES_ENABLED or ref in self.model.document.world.quick_slots
                or self.model.deletion_lock(ref)):
            return "disabled"
        return "normal"

    def _delete_control(self, ref):
        marked = self.model.marked_for_deletion(ref)

        def toggle():
            if self._toggle_deletion(ref):
                self._refresh_tree()

        def toggle_owned():
            self._change_owned([ref], not self.model.is_owned(ref), self._refresh_tree)

        ttk.Button(self.detail, command=toggle_owned, **self._owned_button_options(ref)).pack(anchor="w", pady=(4, 0))
        if self.model.deletion_lock(ref):
            label = self._object_note(ref)
            ttk.Label(self.detail, text=f"{label}. This editor cannot delete the group while any member is Owned.",
                      wraplength=320).pack(anchor="w", pady=(4, 0))
        elif not self.model.can_mark_owned(ref):
            ttk.Label(self.detail, text="No unique saved identity for an Owned mark.",
                      wraplength=320).pack(anchor="w")
        ttk.Button(self.detail, text="Unmark selected" if marked else "Delete selected...",
                   command=toggle, state=self._delete_button_state(ref)).pack(anchor="w", pady=(4, 8))
        if marked:
            root = self.model.delete_planner.candidates[ref].group.root
            ttk.Label(self.detail, text=f"Marked for deletion with the entire {root.name} group. "
                      "Unmark to edit.", wraplength=320).pack(anchor="w")
        return marked

    def _toggle_deletion(self, ref):
        if not ref or self.model.document.world.ref_counts[ref] != 1:
            self.error("Cannot delete", "The selected object has no unique saved reference.")
            return False
        if self.model.marked_for_deletion(ref):
            self._unmark_deletions([ref])
            return True
        return self._mark_deletions([ref], allow_override=True)

    def _unmark_deletions(self, refs):
        self.model.unstage_deletes(refs)
        self.status_var.set("Selected objects are no longer marked for deletion.")
        self.schedule_autosave()

    def _mark_deletions(self, refs, *, allow_override):
        if not es3_delete.CLEANUP_WRITES_ENABLED:
            self.error("Cannot delete", es3_delete.CLEANUP_DISABLED_REASON)
            return False
        if self.model._delete_planner is None:
            with self._busy("Checking saved objects and their references..."):
                self.model.delete_planner
            self.status_var.set(self._state_status())
        planner = self.model.delete_planner
        chosen = [planner.candidates[ref] for ref in refs
                  if ref in planner.candidates and not self.model.marked_for_deletion(ref)]
        free = [c for c in chosen if not c.reason]
        override = list({c.root_ref: c for c in chosen if c.overridable}.values()) if allow_override else []
        blocked = sorted({f"{c.obj.name}: {c.hard}" for c in chosen if c.hard})
        skipped = sorted(c.obj.name for c in chosen if c.overridable and not allow_override)
        if not free and not override:
            self.error("Nothing to delete", "None of the selected objects can be deleted."
                       + ("\n\nBlocked (cannot override):\n" + "\n".join(blocked[:10])
                          if blocked else "")
                       + ("\n\nProtected objects are deleted only when you select them and choose "
                          "Delete selected..." if skipped else ""))
            return False
        names = sorted(c.obj.name for c in free)
        text = ""
        if free:
            text += (f"{len(free)} unprotected object(s):\n" + "\n".join(names[:15])
                     + (f"\n...and {len(names) - 15} more" if len(names) > 15 else "") + "\n\n")
        if override:
            rows = sum(1 for c in chosen if c.overridable)
            lines = []
            for candidate in override[:12]:
                group = candidate.group
                others = [m.name for m in group.members if m is not group.root]
                shown = others if len(override) == 1 else others[:6]
                selected = (f"Deleting {candidate.obj.name} removes this entire group:\n"
                            if candidate.obj is not group.root else "")
                lines.append(selected + f"\u2022 {group.root.name}" + (f" + {len(others)} attached part(s)" if others else "")
                             + "\n    Overrides: " + " ".join(candidate.soft)
                             + (f"\n    Also removes: {', '.join(shown)}"
                                + (" ..." if len(shown) < len(others) else "") if others else ""))
            if len(override) > 12:
                lines.append(f"...and {len(override) - 12} more group(s)")
            text += (f"WARNING: {rows} selected row(s) are PROTECTED ({len(override)} group(s)):\n"
                     + "\n".join(lines) + "\n\n")
        if blocked:
            text += (f"Skipped, blocked from deletion ({len(blocked)}):\n"
                     + "\n".join(blocked[:8]) + ("\n..." if len(blocked) > 8 else "") + "\n\n")
        if skipped:
            text += f"Skipped protected objects (select them to override): {len(skipped)}\n\n"
        if override:
            text += ("The entire group, including attached parts and stored items, will be removed. "
                     "The game or a mod may respawn objects or fail to load the save.\n\n")
        text += ("Close the game first. Autosave is ON: confirming schedules removal without another prompt. "
                 if self.settings["autosave"] else "Close the game first. Choose Save changes to apply. ")
        text += ("Backups are disabled. No recovery copy will be created." if not self.settings["backupLimit"]
                 else "Restore the verified backup to undo a saved deletion.")
        with self._pause_autosave():
            confirmed = messagebox.askyesno(
                "Delete PROTECTED objects?" if override else "Delete from world", text,
                icon="warning" if override else "question", parent=self, default="no")
        if not confirmed:
            return False
        marked, refused = self.model.stage_deletes([c.obj.ref for c in free + override], override=bool(override))
        if refused and not marked:
            self.error("Cannot delete", "\n".join(refused[:10]))
            return False
        self.status_var.set(f"Marked {marked} object group(s) for deletion. Save to apply; close the game first."
                            + (f" {len(refused)} refused." if refused else "")
                            + (f" {len(blocked)} blocked." if blocked else ""))
        if marked:
            self.schedule_autosave()
        return bool(marked)

    def _move_near_player(self, item, *, reopen):
        try:
            target = self.model.stage_move(item)
        except ValueError as exc:
            self.error("Move not staged", exc)
            return
        self.status_var.set(
            f"Staged moving {item.object.name} to X {target[0]:.2f}, Z {target[2]:.2f} near the player. "
            "Save to apply; close the game first.")
        self.schedule_autosave()
        if reopen == "Saved Items":
            self._selected()
        else:
            self._render_task()

    def _maximize(self):
        try:
            result = (self.model.maximize_player(self.settings["targets"])
                      if self.active_task == "Player & Supplies"
                      else self.model.maximize_items(self.settings["targets"]))
            self.status_var.set(f"Staged {result['staged']} values; invalid and unverified values are unchanged.")
            self._refresh_tree()
            self.schedule_autosave()
        except ValueError as exc:
            self.error("Maximize failed", exc)

    def _vehicle_action(self, vehicle_id, action):
        try:
            if action != "both" and not any(vehicle.id == vehicle_id for vehicle in self.model.document.vehicles):
                raise ValueError("Select a vehicle first.")
            result = self.model.vehicle_action(vehicle_id, action, self.settings["targets"])
            self.status_var.set(f"Staged {result['staged']} values; invalid and unverified values are unchanged.")
            self._refresh_tree()
            self.schedule_autosave()
        except ValueError as exc:
            self.error("Vehicle action failed", exc)

    def targets_dialog(self):
        window = tk.Toplevel(self)
        window.configure(background=self.colors["canvas"])
        window.title("Bulk targets")
        window.transient(self)
        window.grab_set()
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Used by Maximize All and Repair & Top Off; changing targets never edits the save.",
                  wraplength=420).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        variables = {}
        for row, (key, label) in enumerate((
                ("ammo", "Ammo and verified capacities"), ("consumables", "Consumables"),
                ("nuts", "Nuts"), ("liquids", "Liquids (% of verified capacity)")), 1):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=4)
            variables[key] = tk.StringVar(value=str(self.settings["targets"][key]))
            ttk.Entry(body, textvariable=variables[key], width=12).grid(row=row, column=1, padx=(12, 0), pady=4)
        def save_targets():
            try:
                values = {}
                for key, var in variables.items():
                    text = var.get()
                    if not text.isascii() or not text.isdecimal():
                        raise ValueError(f"{key} must be a nonnegative whole number.")
                    values[key] = int(text)
                self.settings = self.storage.update_settings({"targets": values})
                self.status_var.set("Bulk targets saved; save values were not changed.")
                window.destroy()
            except (OSError, ValueError) as exc:
                messagebox.showerror("Targets not saved", str(exc), parent=window)
        ttk.Button(body, text="Save targets", style="Select.TButton", command=save_targets).grid(
            row=5, column=0, sticky="w", pady=(12, 0))
        ttk.Button(body, text="Cancel", command=window.destroy).grid(row=5, column=1, pady=(12, 0))

    def reset_drafts(self):
        if not self.model or not self.model.drafts:
            return
        if not messagebox.askyesno("Reset drafts", "Discard all staged changes?", parent=self, default="no"):
            return
        if self.pending_autosave:
            self.after_cancel(self.pending_autosave)
            self.pending_autosave = None
        self.model = EditorModel.from_source(self.storage.source)
        self.uncommitted.clear()
        self.status_var.set("Drafts discarded; the saved file was not changed.")
        self._render_task()

    def review_changes(self):
        if not self.model:
            self.status_var.set("Open a save first.")
            return
        window = tk.Toplevel(self)
        window.configure(background=self.colors["canvas"])
        window.title("Review staged changes")
        window.geometry("720x400")
        tree = ttk.Treeview(window, columns=("saved", "draft", "status"), show="tree headings")
        for column, title in (("#0", "Field"), ("saved", "Saved"), ("draft", "Draft"), ("status", "Status")):
            tree.heading(column, text=title)
            tree.column(column, width=180 if column == "#0" else 140, stretch=True)
        tree.pack(fill="both", expand=True, padx=10, pady=10)
        for identifier, draft in self.model.drafts.items():
            field = self.model.by_id[identifier]
            state = self.model.read(field)
            tree.insert("", "end", text=field["label"],
                        values=(field["value"], draft, state.get("error", "Ready")))
        ttk.Button(window, text="Close", command=window.destroy).pack(pady=(0, 10))

    def export_copy(self, *, edited):
        if not self.model:
            self.status_var.set("Open a save first.")
            return
        try:
            changes = self.model.changes() if edited else None
            source = self.storage.source.path
            name = source.stem + (".edited.es3" if edited else ".original.bak")
            with self._pause_autosave():
                target = filedialog.asksaveasfilename(parent=self, title="Export copy",
                                                      initialfile=name, initialdir=str(source.parent))
                if not target:
                    return
                self.storage.export_copy(Path(target), changes)
            self.status_var.set(f"Exported copy to {target}; drafts remain staged.")
        except (OSError, UnicodeError, ValueError) as exc:
            self.error("Export failed; an incomplete copy may remain", exc)

    def help(self):
        messagebox.showinfo(
            "Quick start help",
            "1. Browse to an Apocalypter .es3 file or load the newest game slot.\n"
            "2. Choose a task and select a field, vehicle, or saved item to edit.\n"
            "3. Save changes and confirm the overwrite, or enable autosave.\n\n"
            "Mark as owned protects the entire group from this editor's deletion commands. "
            "These marks are saved separately. Find them in World Cleanup under Show > Owned.\n\n"
            "In any list, Home and End jump to the first and last row "
            "(Shift+Home/End extends a multi-row selection in World Cleanup). "
            "Right-click a value for Copy Cell or Copy Row.\n\n"
            "Opening creates a verified backup when retention is above zero. "
            "Autosave reuses the recovery point. Zero disables backups. "
            "Only verified existing fields can be edited. The item map is an uncalibrated world-coordinate plot.",
            parent=self,
        )

    def _map_view(self, parent):
        objects = self.model.document.items
        world = self.model.document.world
        def staged_point(item):
            target = self.model.staged_move(item)
            return (dict(zip(("x", "y", "z"), target)) if target is not None
                    else world.position(item.object.transform))

        positioned = [(item, staged_point(item)) for item in objects]
        resolved = [(item, point) for item, point in positioned if point is not None]
        player = world.position(world.player_transform)
        summary = (f"{len(resolved)} items resolved; {len(objects) - len(resolved)} unresolved. "
                   + ("Player position resolved." if player else "Player position unresolved; player zoom unavailable."))
        ttk.Label(parent, text=summary).grid(row=0, column=0, sticky="w")
        points = [point for _, point in resolved] + ([player] if player is not None else [])
        # Normalize before subtracting so even opposite near-limit coordinates cannot overflow.
        unit = max((abs(point[axis]) for point in points for axis in ("x", "z")), default=1.0)
        unit = max(unit, 1.0)
        bounds = [tuple(point[axis] / unit for axis in ("x", "z")) for point in points]
        xs, zs = zip(*bounds) if bounds else ((0.0,), (0.0,))
        span_x, span_z = max(xs) - min(xs), max(zs) - min(zs)
        fit_center = (min(xs) + span_x / 2, min(zs) + span_z / 2)
        zoom_level = 0
        zoom_center = fit_center
        close_up = False
        map_panes = ttk.Panedwindow(parent, orient="horizontal")
        parent.rowconfigure(1, weight=0)
        parent.rowconfigure(3, weight=1)
        map_panes.grid(row=3, column=0, sticky="nsew", pady=8)
        plot = ttk.Frame(map_panes)
        listing = ttk.Frame(map_panes)
        map_panes.add(plot, weight=3)
        map_panes.add(listing, weight=2)
        plot.columnconfigure(0, weight=1)
        plot.rowconfigure(0, weight=1)
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        canvas = tk.Canvas(plot, background=self.colors["entry"], highlightthickness=1,
                           highlightbackground=self.colors["line"], height=360)
        self.map_canvas = canvas
        canvas.grid(row=0, column=0, sticky="nsew")
        selected = tk.StringVar(value="Select a plotted point to inspect it.")
        ttk.Label(parent, textvariable=selected, wraplength=950).grid(row=4, column=0, sticky="w")
        tree = ttk.Treeview(listing, columns=("position",), show="tree headings")
        query = tk.StringVar()
        coordinates_only = tk.BooleanVar(value=False)
        controls = ttk.Frame(parent)
        controls.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(controls, text="Filter").grid(row=0, column=0, sticky="w")
        search = ttk.Entry(controls, textvariable=query, width=28)
        search.grid(row=0, column=1, sticky="w", padx=5)
        coordinate_toggle = ttk.Checkbutton(controls, text="Only items with coordinates",
                                            variable=coordinates_only)
        coordinate_toggle.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ToolTip(search, "Filter by name, type, tag or location. Enter Owned to see only your manual marks.")
        ttk.Label(controls, text="Player and player-owned items are highlighted.").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(controls, text="Icons: bullets = ammo; cross = medical; drop = liquids; "
                  "bowl = food; rifle = weapons; gear = parts; wrench = tools; diamond = other.\n"
                  "Categories use saved names/tags only. +X right, +Z up; distances are world units.",
                  wraplength=950).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))
        zoom_bar = ttk.Frame(parent)
        zoom_bar.grid(row=2, column=0, sticky="w", pady=(8, 0))

        def fit_map():
            nonlocal zoom_level, zoom_center, close_up
            zoom_level, zoom_center, close_up = 0, fit_center, False
            draw()

        def selected_point():
            selection = tree.selection()
            return rows[selection[0]][1] if selection else None

        def zoom(step):
            nonlocal zoom_level, zoom_center
            if zoom_level + step == 0:
                fit_map()
                return
            if zoom_level == 0:
                point = selected_point()
                if point is not None:
                    zoom_center = (point["x"] / unit, point["z"] / unit)
            zoom_level = max(0, min(6, zoom_level + step))
            draw()

        def zoom_to(point, level=3):
            nonlocal zoom_level, zoom_center, close_up
            if point is not None:
                zoom_level, close_up = level, True
                zoom_center = (point["x"] / unit, point["z"] / unit)
                draw()

        zoom_in = ttk.Button(zoom_bar, text="Zoom in", command=lambda: zoom(1))
        zoom_out = ttk.Button(zoom_bar, text="Zoom out", command=lambda: zoom(-1))
        fit_button = ttk.Button(zoom_bar, text="Fit map", command=fit_map)
        player_button = ttk.Button(zoom_bar, text="Zoom to player", command=lambda: zoom_to(player))
        object_button = ttk.Button(zoom_bar, text="Zoom to selected object",
                                   command=lambda: zoom_to(selected_point(), max(3, zoom_level)))
        for button in (zoom_in, zoom_out, fit_button, player_button, object_button):
            button.pack(side="left", padx=(0, 5))
        if player is None:
            player_button.state(["disabled"])

        def wheel_zoom(event):
            # Windows/macOS report delta; X11 reports Button-4 (up) / Button-5 (down).
            up = event.delta > 0 if getattr(event, "num", None) not in (4, 5) else event.num == 4
            if event.delta == 0 and getattr(event, "num", None) not in (4, 5):
                return "break"
            button = zoom_in if up else zoom_out
            if button.instate(["!disabled"]):
                zoom(1 if up else -1)
            return "break"

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind(sequence, wheel_zoom)
        tree.configure(columns=("position", "location"), selectmode="browse")
        tree.column("#0", minwidth=100, width=180)
        tree.column("position", minwidth=90, width=150)
        tree.column("location", minwidth=100, width=180)
        self._register_tree(tree, (("#0", 100, 180), ("position", 90, 150), ("location", 100, 180)))
        tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(listing, orient="horizontal", command=tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        labels = {}
        selected_index = {"value": None}
        rows = {}
        kinds = {}
        for index, (item, point) in enumerate(positioned):
            position = f'{point["x"]:.2f} / {point["z"]:.2f}' if point else "Unresolved"
            owned = world.belongs_to_player(item.object)
            location = item.location
            if owned and item.object.ref not in world.quick_slots:
                location = "Player-owned | " + location
            labels[str(index)] = (f"{item.object.name} | {position} | {location}\n"
                                  + map_player_relation(point, player))
            tag_node = at(item.object.object, "tag")
            kinds[index] = map_item_kind(item.object.name, str(tag_node.value) if tag_node else "")
            extra = " ".join(str(at(item.object.object, key).value)
                             for key in ("__type", "tag") if at(item.object.object, key) is not None)
            rows[str(index)] = (item.object.name, point, position, location, extra,
                                ("player-owned",) if owned else ())
        if world.player_transform is not None:
            position = f'{player["x"]:.2f} / {player["z"]:.2f}' if player is not None else "Unresolved"
            rows["player"] = ("Player", player, position, "Player", "player", ("player",))
            labels["player"] = f"Player | {position}"
        sort = {"column": None, "reverse": False}

        def refresh():
            selection = tree.selection()
            tree.delete(*tree.get_children())
            text = query.get().casefold().strip()
            locations = {}
            for key, (name, point, _, location, extra, _) in rows.items():
                if coordinates_only.get() and point is None:
                    continue
                ref = None if key == "player" else positioned[int(key)][0].object.ref
                note = self._object_note(ref) if ref else ""
                if self._matches_object(text, ref, name, location, extra, note):
                    locations[key] = f"{note} | {location}" if note else location
            visible = list(locations)
            column = sort["column"]
            if column is not None:
                def order(key):
                    row = rows[key]
                    return ((row[1]["x"], row[1]["z"]) if column == "position" and row[1] is not None
                            else (row[0] if column == "#0" else locations[key]).casefold())
                if column == "position":
                    positioned_keys = [key for key in visible if rows[key][1] is not None]
                    visible = sorted(positioned_keys, key=order, reverse=sort["reverse"]) + [
                        key for key in visible if rows[key][1] is None]
                else:
                    visible.sort(key=order, reverse=sort["reverse"])
            for key in visible:
                name, _, position, _, _, tags = rows[key]
                tree.insert("", "end", iid=key, text=name, values=(position, locations[key]), tags=tags)
            if selection and tree.exists(selection[0]):
                tree.selection_set(selection[0])
                tree.focus(selection[0])
                tree.see(selection[0])
            select_from_list()

        def sort_rows(column):
            sort["reverse"] = not sort["reverse"] if sort["column"] == column else False
            sort["column"] = column
            for key, title in (("#0", "Saved item"), ("position", "World X / Z"), ("location", "Location")):
                suffix = (" (descending)" if sort["reverse"] else " (ascending)") if key == column else ""
                tree.heading(key, text=title + suffix, command=lambda c=key: sort_rows(c))
            refresh()

        for column, title in (("#0", "Saved item"), ("position", "World X / Z"), ("location", "Location")):
            tree.heading(column, text=title, command=lambda c=column: sort_rows(c))
        def show_item():
            index = selected_index["value"]
            if index is None or index == "player":
                return
            item = positioned[index][0]
            if self.editable_only.get():
                try:
                    self.settings = self.storage.update_settings({"editableOnly": False})
                except (OSError, ValueError) as exc:
                    self.error("Item filter not saved", exc)
                    return
                self.editable_only.set(False)
            self.show_task("Saved Items")
            row = "item|" + item.id
            parent_id = self.tree.parent(row)
            if parent_id:
                self.tree.item(parent_id, open=True)
            self.tree.selection_set(row)
            self.tree.see(row)
            self._selected()

        actions = ttk.Frame(parent)
        actions.grid(row=5, column=0, sticky="w", pady=(6, 0))
        show_button = ttk.Button(actions, text="Show in Saved Items", style="Select.TButton",
                                 command=show_item, state="disabled")
        show_button.pack(side="left")

        def move_selected():
            index = selected_index["value"]
            if index is not None and index != "player":
                self._move_near_player(positioned[index][0], reopen="Item Map")

        move_button = ttk.Button(actions, text="Move near player", command=move_selected, state="disabled")
        move_button.pack(side="left", padx=5)
        ToolTip(move_button, "Stage moving this existing loose item next to the saved player. "
                "Nothing is created or duplicated; the save changes only when you save.")

        def toggle_owned():
            selection = tree.selection()
            if selection and selection[0] != "player":
                ref = positioned[int(selection[0])][0].object.ref
                self._change_owned([ref], not self.model.is_owned(ref), refresh)

        owned_button = ttk.Button(actions, text="Mark as owned", command=toggle_owned, state="disabled")
        owned_button.pack(side="left", padx=(0, 5))

        def delete_selected():
            selection = tree.selection()
            if not selection or selection[0] == "player":
                return
            index = int(selection[0])
            if self._toggle_deletion(positioned[index][0].object.ref):
                refresh()

        delete_button = ttk.Button(actions, text="Delete selected...", command=delete_selected, state="disabled")
        delete_button.pack(side="left")

        def select_item(index):
            selected_index["value"] = index
            text = labels[str(index)]
            show_button.state(["disabled"] if index == "player" else ["!disabled"])
            if index == "player":
                move_button.state(["disabled"])
                owned_button.configure(**self._owned_button_options(None))
                delete_button.configure(text="Delete selected...", state="disabled")
            else:
                item = positioned[index][0]
                owned_button.configure(**self._owned_button_options(item.object.ref))
                if self.model.deletion_lock(item.object.ref):
                    text = f"{self._object_note(item.object.ref)} | {text}"
                marked = self.model.marked_for_deletion(item.object.ref)
                delete_button.configure(text="Unmark selected" if marked else "Delete selected...",
                                        state=self._delete_button_state(item.object.ref))
                reason = self.model.move_reason(item)
                staged = self.model.staged_move(item)
                move_button.state(["disabled"] if reason or staged else ["!disabled"])
                text += ("\nMarked for deletion with its entire group." if marked
                         else "\nMove near player is staged; save to apply." if staged
                         else f"\nMove near player unavailable: {reason}" if reason else "")
            selected.set(text)
            draw()

        def select_from_list(_event=None):
            selection = tree.selection()
            if selection:
                select_item("player" if selection[0] == "player" else int(selection[0]))
            else:
                selected_index["value"] = None
                selected.set("Select a plotted point or list entry to inspect it.")
                show_button.state(["disabled"])
                move_button.state(["disabled"])
                owned_button.configure(**self._owned_button_options(None))
                delete_button.configure(text="Delete selected...", state="disabled")
                draw()

        def select_from_plot(index):
            if not tree.exists(str(index)):
                query.set("")
                coordinates_only.set(False)
                refresh()
            tree.selection_set(str(index))
            tree.see(str(index))
            select_item(index)

        def select_marker(_event):
            tag = canvas.gettags("current")[0]
            select_from_plot("player" if tag == "player" else int(tag.removeprefix("item")))

        tree.bind("<<TreeviewSelect>>", select_from_list)
        canvas.tag_bind("map-marker", "<Button-1>", select_marker)
        view = {"span": 1.0, "short": 1, "half_x": 0.0, "half_z": 0.0}
        drag = {"start": None, "moved": False}

        def start_drag(event):
            drag["start"], drag["moved"] = (event.x, event.y, zoom_center), False

        def drag_map(event):
            nonlocal zoom_center
            if drag["start"] is None or not zoom_level:
                return
            x0, y0, (cx, cz) = drag["start"]
            dx, dy = event.x - x0, event.y - y0
            # Small movements stay clicks so marker selection is not disturbed.
            if not drag["moved"] and math.hypot(dx, dy) < 4:
                return
            if not drag["moved"]:
                drag["moved"] = True
                canvas.configure(cursor="fleur")
            scale = view["span"] / view["short"]
            want_x, want_z = cx - dx * scale, cz + dy * scale
            half_x, half_z = view["half_x"], view["half_z"]

            def nearest_center(bx, bz):
                return (min(max(want_x, bx - half_x), bx + half_x),
                        min(max(want_z, bz - half_z), bz + half_z))

            # Keep at least one plotted marker fully on screen: stop at the closest
            # center that still shows some point, instead of clamping each axis alone.
            zoom_center = min((nearest_center(bx, bz) for bx, bz in bounds),
                              key=lambda c: math.hypot(c[0] - want_x, c[1] - want_z),
                              default=(cx, cz))
            draw()

        def end_drag(_event):
            if drag["moved"]:
                canvas.configure(cursor="")
            drag["start"], drag["moved"] = None, False

        canvas.bind("<ButtonPress-1>", start_drag)
        canvas.bind("<B1-Motion>", drag_map)
        canvas.bind("<ButtonRelease-1>", end_drag)

        def draw(_event=None):
            zoom_in.state(["!disabled"] if points and zoom_level < 6 else ["disabled"])
            zoom_out.state(["!disabled"] if zoom_level else ["disabled"])
            fit_button.state(["!disabled"] if zoom_level else ["disabled"])
            object_button.state(["!disabled"] if selected_point() is not None else ["disabled"])
            tree.tag_configure("player", background=self.colors["accent"], foreground=self.colors["entry"])
            tree.tag_configure("player-owned", background=self.colors["head"], foreground=self.colors["ink"])
            canvas.delete("all")
            if not points:
                canvas.create_text(20, 20, anchor="nw", text="No positions can be resolved.",
                                   fill=self.colors["ink"])
                return
            width, height = canvas.winfo_width(), canvas.winfo_height()
            usable_width, usable_height = max(1, width - 40), max(1, height - 40)
            short_side = min(usable_width, usable_height)
            span = max(span_x * (short_side / usable_width),
                       span_z * (short_side / usable_height), 1 / unit)
            if close_up:
                span = min(span, 1280 / unit)
            span /= 2 ** zoom_level
            # Viewport half-extents in normalized world units, inset so a whole marker
            # (player circle radius 16 plus outline) stays on screen.
            view.update(span=span, short=short_side,
                        half_x=max(0.0, width / 2 - 20) * span / short_side,
                        half_z=max(0.0, height / 2 - 20) * span / short_side)

            def screen(p):
                dx = (p["x"] / unit - zoom_center[0]) / span
                dz = (p["z"] / unit - zoom_center[1]) / span
                if abs(dx) <= width / (2 * short_side) and abs(dz) <= height / (2 * short_side):
                    return width / 2 + dx * short_side, height / 2 - dz * short_side
                return None

            for index, (_, point) in enumerate(positioned):
                position = screen(point) if point is not None else None
                if position is None:
                    continue
                x, y = position
                tag = f"item{index}"
                canvas.create_oval(x-10, y-10, x+10, y+10, fill=self.colors["entry"],
                                   outline=self.colors["ink"],
                                   width=3 if selected_index["value"] == index else 1,
                                   tags=(tag, "map-marker"))
                icon_tags = (tag, "map-marker", f"icon-{kinds[index]}")

                def line(*coords):
                    canvas.create_line(*(value + (x if i % 2 == 0 else y)
                                         for i, value in enumerate(coords)),
                                       fill=self.colors["ink"], width=2, tags=icon_tags)

                kind = kinds[index]
                if kind == "ammo":
                    for offset in (-3, 3):
                        line(offset-1, 5, offset-1, -3, offset, -5, offset+1, -3, offset+1, 5)
                elif kind == "medical":
                    line(-6, 0, 6, 0)
                    line(0, -6, 0, 6)
                elif kind == "liquid":
                    line(0, -7, -5, 2, -3, 6, 3, 6, 5, 2, 0, -7)
                elif kind == "food":
                    line(-6, -2, 6, -2, 3, 5, -3, 5, -6, -2)
                    line(0, -6, 0, -4)
                elif kind == "weapon":
                    line(-7, -2, 7, -2)
                    line(-7, -2, -7, 3, -3, 0, 3, 0)
                    line(1, 0, 3, 5)
                elif kind == "part":
                    for dx, dy in ((6, 0), (0, 6), (4, 4), (4, -4)):
                        line(-dx, -dy, dx, dy)
                    canvas.create_oval(x-3, y-3, x+3, y+3, fill=self.colors["entry"],
                                       outline=self.colors["ink"], tags=icon_tags)
                elif kind == "tool":
                    line(-5, 6, 2, -1, 5, -1, 7, -4, 3, -3, 3, -7, 0, -5, 0, -2, -5, 6)
                else:
                    line(0, -6, 6, 0, 0, 6, -6, 0, 0, -6)
            position = screen(player) if player is not None else None
            if position is not None:
                x, y = position
                canvas.create_oval(x-16, y-16, x+16, y+16, fill=self.colors["accent"],
                                        outline=self.colors["entry"], tags=("player", "map-marker"),
                                        width=4 if selected_index["value"] == "player" else 3)
                canvas.create_oval(x-4, y-9, x+4, y-1, fill=self.colors["entry"],
                                   outline=self.colors["ink"], tags=("player", "map-marker"))
                canvas.create_line(x, y, x, y+9, x-7, y+12, x, y+9, x+7, y+12,
                                   fill=self.colors["entry"], width=3, tags=("player", "map-marker"))
                canvas.create_line(x-8, y+2, x+8, y+2, fill=self.colors["entry"],
                                   width=3, tags=("player", "map-marker"))
                canvas.create_text(x, y-24, text="PLAYER", fill=self.colors["ink"],
                                   font=("TkDefaultFont", 10, "bold"), tags=("player", "map-marker"))
        canvas.bind("<Configure>", draw)
        self.map_draw = draw
        query_trace = query.trace_add("write", lambda *_args: refresh())
        search.bind("<Destroy>", lambda _event: query.trace_remove("write", query_trace))
        coordinate_toggle.configure(command=refresh)
        refresh()


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--timing", "--smoke-test") and len(sys.argv) != 3:
        print(f"Usage: {Path(sys.argv[0]).name} {sys.argv[1]} <save.es3>", file=sys.stderr)
        raise SystemExit(2)
    if len(sys.argv) == 3 and sys.argv[1] == "--timing":
        from timing_report import report
        text = report(Path(sys.argv[2]))
        if sys.stdout is not None:
            print(text)
        else:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("Apocalypter Save Editor timing", text, parent=root)
            root.destroy()
        return
    if os.name == "nt":
        if len(sys.argv) == 3 and sys.argv[1] == "--smoke-test":
            path = Path(sys.argv[2])
            app = EditorGUI(path.parent / "smoke-settings.json", path.parent / "smoke-legacy",
                            discover_latest=False, start_zoomed=True)
            zoomed = app.state() == "zoomed"
            app.withdraw()
            try:
                if not zoomed:
                    raise ValueError("The smoke-test window did not start maximized.")
                source = app.storage.open(path)
                app.model = EditorModel.from_source(source)
                for task in ("Player & Supplies", "Vehicles", "Saved Items", "Item Map", "World Cleanup", "Settings", "Mod Manager"):
                    app.show_task(task)
                    app.update()
                app.after(100, app.destroy)
                app.mainloop()
            except (OSError, UnicodeError, ValueError):
                app.destroy()
                raise
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    try:
        app = EditorGUI(start_zoomed=True)
    except (OSError, UnicodeError, ValueError) as exc:
        root = tk._default_root or tk.Tk()
        root.withdraw()
        messagebox.showerror("Could not start Apocalypter Save Editor", str(exc), parent=root)
        root.destroy()
        return
    app.mainloop()


if __name__ == "__main__":
    main()
