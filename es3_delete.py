"""Remove saved world objects the way the game does when one is destroyed.

Evidence (installed game data): the save FSM writes newGOArray_Items / newGOArray_Cars
from live object lists, and the `DeleteDestroyedItems` FSM only removes destroyed
objects from those lists. No game FSM deletes ES3 keys, so a destroyed object simply
disappears from its array; its keyed record is never read again (many saved objects
have no record at all). This module removes the array entry and the object's own
keyed record, and refuses whenever anything else in the save mentions the object.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace

from es3_parser import Node, at, parse
from es3_modstate import MAGAZINES_KEY, MERCHANTS_KEY, cleanup_history, magazine_history, read_mod_state
from es3_world import RECORD_WRAPPER, OwnedKeys, SavedObject, WorldTransforms

DELETE_PREFIX = "delete:"
CLEANUP_WRITES_ENABLED = True
CLEANUP_DISABLED_REASON = "World Cleanup writes are disabled."
# Objects within this horizontal (X/Z) distance of the saved player are never deleted, in world units
# (Unity units are conventionally meters; not verified in game).
DEFAULT_RADIUS = 100.0
MIN_RADIUS = 25.0
MAX_RADIUS = 5000.0
ARRAYS = ("newGOArray_Items", "newGOArray_Cars")
RECORD_ONLY = "record"  # vehicle saved only as the owner of its own keyed record
_ID = re.compile(r"(?<!\d)\d{6,}(?!\d)")
_PARENT = re.compile(r'"parent"\s*:\s*\{\s*"_ES3Ref"\s*:\s*"(\d+)"\s*\}')


def _encoded_names(name: str) -> set[str]:
    """Escaped spellings mods use for object names (Apocapocket URL-encodes, e.g. %28Clone%29)."""
    from urllib.parse import quote, quote_plus
    forms = {quote(name, safe=""), quote_plus(name, safe=""), quote(name, safe="()")}
    forms |= {re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), form) for form in forms}
    forms.add(name.replace("(", "\\u0028").replace(")", "\\u0029"))
    forms.discard(name)
    return forms


def _value(node: Node | None):
    return node.value if node is not None else None


def kind_of(obj: SavedObject, array: str) -> str:
    base = re.sub(r"\(Clone\)\d*$", "", obj.name)
    if array in ("newGOArray_Cars", RECORD_ONLY):
        return "vehicle"
    return "corpse" if base.endswith("_Dead") else "item"


def _defined_ids(node: Node, out: set[str]) -> None:
    """IDs this subtree defines (not plain pointers to other objects)."""
    if node.kind == "object":
        props = node.props
        ref = props.get("_ES3Ref")
        if ref is not None and ref.kind == "string" and set(props) != {"_ES3Ref"}:
            out.add(ref.value)
        for key in ("transformID", "goID"):
            value = props.get(key)
            if value is not None and value.kind == "string":
                out.add(value.value)
        for name, child in props.items():
            if name != "es3Prefab":
                _defined_ids(child, out)
    elif node.kind == "array":
        for child in node.items:
            _defined_ids(child, out)


def _member_span(text: str, key: str, value: Node) -> int:
    """Start offset of the quoted key that precedes a root member's value."""
    token = '"' + key + '"'
    start = text.rfind(token, 0, value.start)
    if start < 0 or not re.fullmatch(r"\s*:\s*", text[start + len(token):value.start]):
        raise ValueError(f"Cannot locate the saved key {key!r}.")
    return start


def _removal_spans(spans: list[tuple[int, int]], deleted: set[int]) -> list[tuple[int, int]]:
    """Spans to cut so the remaining comma-separated members stay well formed."""
    kept = [i for i in range(len(spans)) if i not in deleted]
    if not kept:
        return [(spans[0][0], spans[-1][1])] if spans else []
    first = kept[0]
    cuts = [(spans[0][0], spans[first][0])] if first > 0 else []
    cuts += [(spans[i - 1][1], spans[i][1]) for i in sorted(deleted) if i > first]
    return cuts


# Mod keys named by one object's ES3 reference. Verified from WildWasteland.dll: LightPersistence and
# HingePersistence build these names from the live object's reference and read them only for an existing object.
_OWNED_KEY = re.compile(r"(?:WildWasteland\.LightSwitches\.|apocasaver\.object\.)(\d+)(?:\.hinge-rotation)?")
PLAYER, AMBIGUOUS = "player", "ambiguous"


@dataclass(frozen=True)
class Group:
    """A root object plus everything attached to it, deleted together."""
    root: SavedObject
    members: tuple[SavedObject, ...]
    keys: tuple[str, ...]
    hard: str | None
    soft: tuple[str, ...]
    owned_by: str | None = None


@dataclass(frozen=True)
class Candidate:
    obj: SavedObject
    array: str
    kind: str
    reason: str | None
    record_key: str | None = None
    hard: str | None = None
    soft: tuple[str, ...] = ()
    group: Group | None = None

    @property
    def root_ref(self) -> str | None:
        return self.group.root.ref if self.group is not None else self.obj.ref

    @property
    def overridable(self) -> bool:
        """Protected only by reasons the user may knowingly override."""
        return self.hard is None and bool(self.soft) and self.group is not None


class DeletePlanner:
    def __init__(self, text: str, tree: Node | None = None, radius: float = DEFAULT_RADIUS,
                 *, owned: OwnedKeys = frozenset()):
        if not MIN_RADIUS <= radius <= MAX_RADIUS:
            raise ValueError(f"The protection radius must be {MIN_RADIUS:g} to {MAX_RADIUS:g} units.")
        self.text = text
        self.radius = float(radius)
        self.owned = owned
        self.tree = tree if tree is not None else parse(text)
        self.world = world = WorldTransforms(self.tree)
        transform = world.player_transform
        self.player = world.position(transform) if transform is not None else None
        self.id_counts = Counter(_ID.findall(text))
        self.parent_counts = Counter(_PARENT.findall(text))
        self.objects = world.items + world.cars
        self.array_of: dict[int, str] = {}
        self.elements: dict[int, Node] = {}
        for array in ARRAYS:
            node = at(self.tree, array, "value", "array")
            for obj in (world.items if array == ARRAYS[0] else world.cars):
                if obj.source == "record":
                    self.array_of[id(obj)] = RECORD_ONLY
                elif obj.source == "array":
                    self.array_of[id(obj)] = array
                    if node is not None and obj.index < len(node.items):
                        self.elements[id(obj)] = node.items[obj.index]
        self.records: dict[int, tuple[Node | None, bool]] = {}
        self.defined: dict[int, set[str]] = {}
        self.inner: dict[int, set[str]] = {}
        owners: dict[str, set[int]] = {}
        for obj in self.objects:
            record, own = self._own_record(obj)
            self.records[id(obj)] = (record, own)
            ids: set[str] = set()
            _defined_ids(self.elements.get(id(obj), obj.object), ids)
            if record is not None and own:
                _defined_ids(record, ids)
            ids |= {i for i in (obj.ref, obj.transform_id) if isinstance(i, str)}
            self.defined[id(obj)] = ids
            self.inner[id(obj)] = _prefab_refs(obj.object)
            for i in ids | self.inner[id(obj)]:
                owners.setdefault(i, set()).add(id(obj))
        self.owners = owners
        # Records of parts that exist only as their own keyed record (no list entry), parented to a
        # Transform inside another saved object, such as an engine on a record-only car's hinge.
        names = {obj.name for obj in self.objects}
        self.record_parts: list[tuple[str, Node, str, set[str], set[str]]] = []
        for key, record in self.tree.props.items():
            if key in names or _value(at(record, "__type")) != RECORD_WRAPPER:
                continue
            owner = at(record, "value", "objs", "owner")
            if owner is None or _value(at(owner, "__type")) != "GameObject":
                continue
            components = at(owner, "components")
            first = components.items[0] if components is not None and components.kind == "array" and components.items else None
            parent = _value(at(first, "parent", "_ES3Ref"))
            if _value(at(first, "__type")) != "Transform" or not isinstance(parent, str):
                continue
            part_ids: set[str] = set()
            _defined_ids(record, part_ids)
            self.record_parts.append((key, record, parent, part_ids, _prefab_refs(owner)))
        self.by_id = {id(obj): obj for obj in self.objects}
        player = at(self.tree, "Player", "value", "objs", "Player")
        self.player_ids: set[str] = set(world.player_parent_refs) | set(world.known_slots)
        if player is not None:
            _defined_ids(player, self.player_ids)
            self.player_ids |= _prefab_refs(player)
        self.player_parent = _value(at(transform, "parent", "_ES3Ref"))
        in_car = at(self.tree, "PlayerInCar", "value")
        in_car_value = in_car.implicit if in_car is not None and in_car.implicit is not None else at(in_car, "value")
        self.player_in_car = not (in_car is None or in_car_value is not None and in_car_value.kind == "number"
                                  and in_car_value.value == 0)
        self.mods = read_mod_state(self.tree)
        self.cleanup_names = cleanup_history(self.tree)
        self.magazine_names = magazine_history(self.tree)
        self.patrol_text = self.mods.patrol_text
        self.member_spans = {(s.start, s.end): key for key, s in self.tree.props.items()}
        self.children: dict[int, list[SavedObject]] = {}
        self.parents: dict[int, object] = {}
        for obj in self.objects:
            parent = self._parent(obj)
            self.parents[id(obj)] = parent
            if isinstance(parent, SavedObject):
                self.children.setdefault(id(parent), []).append(obj)
        self._groups: dict[int, Group] = {}
        self._base_groups: dict[int, Group] = {}
        self._runs: list[str] | None = None
        self._haystacks: dict[str, str] = {}
        self.candidates: dict[str, Candidate] = {}
        for obj in self.objects:
            if obj.source not in ("array", "record") or not isinstance(obj.ref, str) or obj.ref in self.candidates:
                continue
            self.candidates[obj.ref] = self._judge(obj)
        self._runs, self._haystacks = None, {}

    def _own_record(self, obj: SavedObject) -> tuple[Node | None, bool]:
        record = at(self.tree, obj.name)
        if record is None:
            return None, True
        if obj.source == "record":
            return record, True
        owner = at(record, "value", "objs", "owner")
        own_wrapper = (_value(at(record, "__type")) == RECORD_WRAPPER
                       and _value(at(owner, "_ES3Ref")) == obj.ref)
        # Per-instance state saved by exact instance name (for example wheel Condition).
        own_state = _value(at(record, "__type")) == "System.Object" and at(record, "value", "objs") is None
        return record, own_wrapper or own_state

    def _parent(self, obj: SavedObject):
        if obj.parent_ref in self.player_ids or self.world.belongs_to_player(obj):
            return PLAYER
        if obj.parent_state == "root":
            return None
        found = self.owners.get(obj.parent_ref, set()) - {id(obj)}
        if obj.parent_state != "linked" or len(found) != 1:
            return AMBIGUOUS
        return self.by_id[next(iter(found))]

    def _root(self, obj: SavedObject):
        seen = set()
        while True:
            if id(obj) in seen:
                return AMBIGUOUS
            seen.add(id(obj))
            parent = self.parents[id(obj)]
            if parent is None:
                return obj
            if not isinstance(parent, SavedObject):
                return parent
            obj = parent

    def _haystack(self, needle: str) -> str:
        """A shorter text with exactly the same occurrences of needle as self.text.

        A needle without '"' cannot span two quote-free runs, so the runs that contain one of its anchors,
        joined by '"', keep its non-overlapping count; each run is still followed by '"' or the end, so a
        trailing (?!\\d) check matches the same way. Other needles use the full text.
        """
        if '"' in needle:
            return self.text
        anchor = next((a for a in ("(Clone)", "%", "+", "\\") if a in needle), None)
        if anchor is None:
            return self.text
        if anchor not in self._haystacks:
            if self._runs is None:
                self._runs = self.text.split('"')
            self._haystacks[anchor] = '"'.join(run for run in self._runs if anchor in run)
        return self._haystacks[anchor]

    def _safe_name_spans(self, name: str) -> list[tuple[int, int]]:
        """Mentions proven harmless when the object is gone (verified from WildWasteland.dll)."""
        spans = []
        entry = self.cleanup_names.get(name)
        if entry is not None:
            spans.append((entry.start, entry.end))
        node = self.tree.props.get(MERCHANTS_KEY)
        if node is not None and name == self.mods.last_car and self.text.count(name, node.start, node.end) == 1:
            spans.append((node.start, node.end))
        return spans

    def _where(self, token: str, spans: list[tuple[int, int]]) -> str:
        """Top-level keys (first three) that mention token outside spans, as digit-bounded text."""
        if not hasattr(self, "_key_starts"):
            ordered = sorted(self.member_spans.items())
            self._key_starts = [s for (s, _e), _k in ordered]
            self._key_spans = ordered
        text, keys, pos = self.text, [], self.text.find(token)
        while pos != -1 and len(keys) <= 3:
            end = pos + len(token)
            # Same matches as re.finditer(r"(?<!\d)token(?!\d)"): \d is str.isdecimal, non-overlapping.
            if (pos and text[pos - 1].isdecimal()) or (end < len(text) and text[end].isdecimal()):
                pos = text.find(token, pos + 1)
                continue
            if not any(s <= pos < e for s, e in spans):
                j = bisect_right(self._key_starts, pos) - 1
                (start, stop), key = self._key_spans[j] if j >= 0 else ((0, 0), "?")
                key = key if start <= pos < stop else "?"
                if key not in keys:
                    keys.append(key)
            pos = text.find(token, end) if token else -1
        return ", ".join(keys[:3]) + (" and more" if len(keys) > 3 else "")

    def _group(self, root: SavedObject) -> Group:
        if id(root) in self._groups:
            return self._groups[id(root)]
        if id(root) in self._base_groups:
            return self._with_protections(self._base_groups[id(root)])
        members, queue = [], [root]
        while queue:
            obj = queue.pop()
            members.append(obj)
            queue.extend(self.children.get(id(obj), []))
        member_ids = {id(m) for m in members}
        hard, soft, keys, spans = None, [], [], []

        def block(reason):
            nonlocal hard
            hard = hard or reason

        world = self.world
        if root.source == "record":
            soft.append("Saved only in its own record, not in the game's vehicle list, so the game does not place "
                        "it in the world (the Vulture saved this way was gone in game). Deleting removes that "
                        "leftover record and anything attached to it.")
        if _value(at(root.object, "active")) is not True:
            soft.append("Inactive (hidden) object.")
        for obj in members:
            element = self.elements.get(id(obj))
            if obj.source == "record" and obj is root:
                element = None
            elif obj.source != "array" or element is None:
                block(f"Deleting this could damage the save: the saved entry of {obj.name} could not be located.")
                continue
            if (not isinstance(obj.ref, str) or world.ref_counts[obj.ref] != 1
                    or not isinstance(obj.transform_id, str)
                    or world.transforms.get(obj.transform_id) is not obj.transform):
                block(f"Deleting this could remove the wrong object: {obj.name} shares its saved identity with another object.")
            if element is not None:
                spans.append((element.start, element.end))
            record, own = self.records[id(obj)]
            if not own:
                block(f"Deleting this could remove another object's data: a saved record named {obj.name} does not belong to it.")
            elif record is not None:
                sale = at(record, "value", "objs", "ForBuyInt")
                if sale is not None:
                    amount = sale.implicit if sale.implicit is not None else at(sale, "value")
                    if amount is None or amount.kind != "number" or amount.value != 0:
                        soft.append(f"{obj.name} is a shop item (for sale).")
                keys.append(obj.name)
                spans.append((_member_span(self.text, obj.name, record), record.end))
        all_ids = set().union(*(self.defined[id(m)] | self.inner[id(m)] for m in members))
        part_ids: set[str] = set()
        part_inner: set[str] = set()
        part_keys: list[str] = []
        pending = list(self.record_parts)
        while True:
            found = [part for part in pending
                     if (part[2] in all_ids and self.owners.get(part[2], set()) <= member_ids)
                     or part[2] in part_ids or part[2] in part_inner]
            if not found:
                break
            for part in found:
                pending.remove(part)
                key, record, _parent, ids, inner_ids = part
                part_inner |= inner_ids
                part_keys.append(key)
                keys.append(key)
                spans.append((_member_span(self.text, key, record), record.end))
                part_ids |= ids
        all_ids |= part_ids
        for key, value in self.tree.props.items():
            match = _OWNED_KEY.fullmatch(key)
            if match and match.group(1) in all_ids and self.owners.get(match.group(1), set()) <= member_ids:
                keys.append(key)
                spans.append((_member_span(self.text, key, value), value.end))
        if self.player_parent in all_ids:
            block("Deleting this would break your character: the saved player is inside this object.")
        if hard is None:
            ids = set().union(*(self.defined[id(m)] for m in members)) | part_ids
            within = Counter(i for s, e in spans for i in _ID.findall(self.text, s, e))
            for i in sorted(ids):
                if _ID.fullmatch(i) and self.id_counts[i] - within[i]:
                    block(f"Deleting this would leave {self._where(i, spans)} pointing at a missing object.")
                    break
        if hard is None:
            inside = Counter(m for s, e in spans for m in _PARENT.findall(self.text, s, e))
            inner = set().union(*(self.inner[id(m)] for m in members))
            if any(self.parent_counts[i] - inside[i] for i in inner):
                block("Deleting this would leave other objects attached to nothing: they hang on a reference it shares with other objects.")
        if any(obj.name in self.cleanup_names for obj in members):
            soft.append("Wild Wasteland lists this object or its contents as protected from automatic cleanup.")
        if hard is None:
            for obj in members:
                if reason := world.pocket_block(obj):
                    block(reason)
                    break
                name_pattern = re.compile(re.escape(obj.name) + r"(?!\d)")
                allowed = spans + self._safe_name_spans(obj.name)
                plain_out = self._haystack(obj.name).count(obj.name) - sum(
                    self.text.count(obj.name, s, e) for s, e in allowed)
                if plain_out and len(name_pattern.findall(self._haystack(obj.name))) - sum(
                        len(name_pattern.findall(self.text, s, e)) for s, e in allowed):
                    block(f"Deleting this would leave {self._where(obj.name, allowed)} naming a missing object ({obj.name}).")
                    break
                for form in _encoded_names(obj.name):
                    outside = self._haystack(form).count(form) - sum(self.text.count(form, s, e) for s, e in spans)
                    if form in self.magazine_names:
                        ledger = self.tree.props[MAGAZINES_KEY]
                        # Discount just the exact magazine key, never a second mention in a quick slot.
                        if self.text.count(f"M|{form}|", ledger.start, ledger.end) == 1:
                            outside -= 1
                            soft.append(f"Includes {obj.name} with saved per-weapon ammo history.")
                    if outside:
                        block(f"Deleting this would break your Apocapocket quick slot or another mod list that names {obj.name}.")
                        break
                if hard:
                    break
        if self.array_of.get(id(root)) in ("newGOArray_Cars", RECORD_ONLY):
            if self.player_in_car:
                block("Deleting this could delete the car you are sitting in: the save says you are in a vehicle (PlayerInCar is not 0).")
            soft.append("It is a vehicle.")
        if len(members) > 1:
            soft.append(f"{len(members) - 1} attached part(s) are deleted with it.")
        if part_keys:
            soft.append(f"Also removes {len(part_keys)} leftover part record(s) with no world object: "
                        + ", ".join(part_keys[:4]) + (" ..." if len(part_keys) > 4 else "") + ".")
        mod_keys = [k for k in keys if _OWNED_KEY.fullmatch(k)]
        if mod_keys:
            soft.append(f"Removes {len(mod_keys)} mod setting key(s) that belong only to it "
                        "(light switches or hinge state).")
        for obj in members:
            if obj.name in self.mods.owned:
                soft.append(f"Likely yours{'' if obj is root else ' (' + obj.name + ')'}: {self.mods.owned[obj.name]}")
        if self.mods.last_car and any(m.name == self.mods.last_car for m in members):
            soft.append("Wild Wasteland's merchant perk keeps its name (lastCar) and falls back to the nearest car.")
        if self.mods.patrol_unreadable and any(m.name in self.patrol_text for m in members):
            soft.append("Apocapatrol lists it, but its patrol data could not be decoded.")
        if any(self.mods.entered(m.name) for m in members):
            soft.append("You have sat in this vehicle (Patrols marks it as the player's).")
        if self.patrol_text and any(m.name in self.patrol_text for m in members):
            soft.append("Apocapatrol lists it as a patrol car; the mod logs \"not found\" and retires it.")
        if self.distance(root) is None:
            block("Deleting this could remove something right next to you: the player's or this object's saved position cannot be read.")
        base = Group(root, tuple(members), tuple(dict.fromkeys(keys)), hard, tuple(soft))
        self._base_groups[id(root)] = base
        return self._with_protections(base)

    def _owned_member(self, group: Group) -> str | None:
        for obj in group.members:
            if (obj.ref, obj.name) in self.owned:
                return obj.name
        # A part marked in another snapshot may now exist only as a keyed owner record.
        for key in group.keys:
            owner = at(self.tree, key, "value", "objs", "owner")
            ref = _value(at(owner, "_ES3Ref"))
            name = _value(at(owner, "name")) or key
            if (ref, name) in self.owned:
                return name
        return None

    def _with_protections(self, base: Group) -> Group:
        """Apply mutable protections without changing the cached structural checks."""
        distance = self.distance(base.root)
        group = (replace(base, soft=base.soft + (f"Within {self.radius:g} units of the player horizontally "
                                                 f"({distance:.0f}).",))
                 if distance is not None and distance < self.radius else base)
        if self.owned and (name := self._owned_member(base)):
            reason = f"An Owned mark on {name} prevents deletion of this entire group."
            group = replace(group, owned_by=name, hard=reason + (f" {base.hard}" if base.hard else ""))
        self._groups[id(base.root)] = group
        return group

    def set_radius(self, radius: float) -> None:
        """Change the protection radius; same result as a new planner, without rescanning the save."""
        if not MIN_RADIUS <= radius <= MAX_RADIUS:
            raise ValueError(f"The protection radius must be {MIN_RADIUS:g} to {MAX_RADIUS:g} units.")
        self.radius = float(radius)
        self._refresh_protections()

    def set_owned(self, owned: OwnedKeys) -> None:
        self.owned = owned
        self._refresh_protections()

    def _refresh_protections(self) -> None:
        self._groups = {}
        self.candidates = {ref: self._judge(candidate.obj) for ref, candidate in self.candidates.items()}

    def _judge(self, obj: SavedObject) -> Candidate:
        array = self.array_of[id(obj)]
        kind = kind_of(obj, array)
        root = self._root(obj)
        if root == PLAYER:
            hard = self.world.pocket_block(obj) or (
                "Deleting this would break your inventory: it is carried, equipped or stored by your character.")
            return Candidate(obj, array, kind, hard, hard=hard)
        if root == AMBIGUOUS:
            hard = "Deleting this could break whatever it is attached to: that parent cannot be uniquely identified."
            return Candidate(obj, array, kind, hard, hard=hard)
        group = self._group(root)
        hard, soft = group.hard, group.soft
        if root is not obj:
            soft = (f"Attached to {root.name}; the whole group is deleted together.",) + soft
            if hard:
                hard = f"Part of {root.name}. {hard}"
        reason = hard or ("; ".join(soft) if soft else None)
        record_key = obj.name if obj.name in group.keys else None
        return Candidate(obj, array, kind, reason, record_key, hard, soft, group)

    def distance(self, obj: SavedObject) -> float | None:
        """Horizontal X/Z distance from the saved player, in world units (height ignored)."""
        point = self.world.position(obj.transform) if obj.transform is not None else None
        if point is None or self.player is None:
            return None
        return math.hypot(point["x"] - self.player["x"], point["z"] - self.player["z"])

    def reason(self, ref: str) -> str | None:
        candidate = self.candidates.get(ref)
        return "This object is not in the saved object lists." if candidate is None else candidate.reason


def _prefab_refs(node: Node | None) -> set[str]:
    refs = at(node, "es3Prefab", "refs")
    if refs is None or refs.kind != "object":
        return set()
    return {v.value for v in refs.props.values() if v.kind == "string" and v.value}


def apply_deletes(text: str, refs, overrides=(), edited=(), tree: Node | None = None,
                  *, owned: OwnedKeys = frozenset()) -> str:
    """Delete each chosen group (entries, own records, owned mod keys); verify or raise.

    refs: group root references. overrides: refs whose overridable protections the user approved.
    """
    return apply_deletes_checked(text, refs, overrides, edited, tree, owned=owned)[0]


def apply_deletes_checked(text: str, refs, overrides=(), edited=(),
                          tree: Node | None = None, *, owned: OwnedKeys = frozenset()) -> tuple[str, Node | None]:
    """apply_deletes, also returning the verification parse of the result (None if nothing was deleted)."""
    refs, overrides, edited = set(refs), set(overrides), set(edited)
    if not refs:
        return text, None
    if not CLEANUP_WRITES_ENABLED:
        raise ValueError(CLEANUP_DISABLED_REASON)
    tree = tree if tree is not None else parse(text)
    # Staging enforces the chosen radius; the write re-checks at the minimum radius as a floor.
    planner = DeletePlanner(text, tree, MIN_RADIUS, owned=owned)
    groups: dict[int, Group] = {}
    for ref in refs:
        candidate = planner.candidates.get(ref)
        if candidate is None or candidate.group is None:
            raise ValueError(f"{ref}: {planner.reason(ref)}")
        if candidate.hard or (candidate.soft and ref not in overrides):
            raise ValueError(f"{candidate.obj.name}: {candidate.reason}")
        groups[id(candidate.group.root)] = candidate.group
    members = {id(m): m for g in groups.values() for m in g.members}
    deleted_refs = {m.ref for m in members.values()}
    if deleted_refs & edited:
        raise ValueError("An object marked for deletion also has other edits; reset its edits first.")
    cuts = []
    for array in ARRAYS:
        node = at(tree, array, "value", "array")
        indexes = {m.index for m in members.values() if planner.array_of.get(id(m)) == array}
        if indexes:
            cuts += _removal_spans([(item.start, item.end) for item in node.items], indexes)
    root_members = list(tree.props.items())
    keys = {k for g in groups.values() for k in g.keys}
    if keys:
        spans = [(_member_span(text, key, value), value.end) for key, value in root_members]
        cuts += _removal_spans(spans, {i for i, (key, _) in enumerate(root_members) if key in keys})
    result = text
    for start, end in sorted(cuts, reverse=True):
        result = result[:start] + result[end:]
    check = parse(result)
    world = WorldTransforms(check)
    before = WorldTransforms(tree)
    remaining = {o.ref for o in world.items + world.cars}
    expected = {o.ref for o in before.items + before.cars} - deleted_refs
    if deleted_refs & remaining or remaining != expected:
        raise ValueError("The deletion did not verify after editing; nothing was written.")
    if set(check.props) != {key for key, _ in root_members} - keys:
        raise ValueError("Unrelated saved records changed during deletion; nothing was written.")
    left = Counter(_ID.findall(result))
    if any(left[i] for m in members.values() for i in (m.ref, m.transform_id)):
        raise ValueError("A deleted object is still referenced; nothing was written.")
    return result, check
