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
from collections import Counter
from dataclasses import dataclass

from es3_parser import Node, at, parse
from es3_world import RECORD_WRAPPER, SavedObject, WorldTransforms

DELETE_PREFIX = "delete:"
CLEANUP_WRITES_ENABLED = True
CLEANUP_DISABLED_REASON = "World Cleanup writes are disabled."
# Objects within this straight-line distance of the saved player are never deleted.
# 1 world unit = 1 m (verified from game/mod code: vanilla DeleteFarAwayItems uses 5000 = 5 km).
DEFAULT_RADIUS = 100.0
MIN_RADIUS = 25.0
MAX_RADIUS = 5000.0
ARRAYS = ("newGOArray_Items", "newGOArray_Cars")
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
    if array == "newGOArray_Cars":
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


@dataclass(frozen=True)
class Candidate:
    obj: SavedObject
    array: str
    kind: str
    reason: str | None
    record_key: str | None


class DeletePlanner:
    def __init__(self, text: str, tree: Node | None = None, radius: float = DEFAULT_RADIUS):
        if not MIN_RADIUS <= radius <= MAX_RADIUS:
            raise ValueError(f"The protection radius must be {MIN_RADIUS:g} to {MAX_RADIUS:g} m.")
        self.text = text
        self.radius = float(radius)
        self.tree = tree if tree is not None else parse(text)
        self.world = WorldTransforms(self.tree)
        transform = self.world.player_transform
        self.player = self.world.position(transform) if transform is not None else None
        self.id_counts = Counter(_ID.findall(text))
        self.parent_counts = Counter(_PARENT.findall(text))
        self.candidates: dict[str, Candidate] = {}
        for array in ARRAYS:
            node = at(self.tree, array, "value", "array")
            objs = [o for o in (self.world.items if array == ARRAYS[0] else self.world.cars)
                    if o.source == "array"]
            for obj in objs:
                element = node.items[obj.index] if node is not None and obj.index < len(node.items) else None
                candidate = self._judge(obj, array, element)
                if isinstance(obj.ref, str) and obj.ref not in self.candidates:
                    self.candidates[obj.ref] = candidate

    def _outside(self, token: str, spans: list[tuple[int, int]]) -> int:
        pattern = re.compile(r"(?<!\d)" + re.escape(token) + r"(?!\d)")
        return self.id_counts[token] - sum(len(pattern.findall(self.text, s, e)) for s, e in spans)

    def _judge(self, obj: SavedObject, array: str, element: Node | None) -> Candidate:
        kind = kind_of(obj, array)

        def refuse(reason):
            return Candidate(obj, array, kind, reason, None)

        world = self.world
        if element is None:
            return refuse("The saved object entry could not be located.")
        if obj.parent_state != "root":
            return refuse("Attached, stored, equipped or mounted objects are not deleted.")
        if (not isinstance(obj.ref, str) or world.ref_counts[obj.ref] != 1
                or not isinstance(obj.transform_id, str)
                or world.transforms.get(obj.transform_id) is not obj.transform):
            return refuse("This object's saved identity is not unique.")
        if _value(at(obj.object, "active")) is not True:
            return refuse("Inactive (hidden) objects are not deleted.")
        record_key, spans = None, [(element.start, element.end)]
        record = at(self.tree, obj.name)
        if record is not None:
            owner = at(record, "value", "objs", "owner")
            own_wrapper = (_value(at(record, "__type")) == RECORD_WRAPPER
                           and _value(at(owner, "_ES3Ref")) == obj.ref)
            # Per-instance state saved by exact instance name (for example wheel Condition).
            own_state = _value(at(record, "__type")) == "System.Object" and at(record, "value", "objs") is None
            if not (own_wrapper or own_state):
                return refuse("A saved record with this object's name does not belong to it.")
            sale = at(record, "value", "objs", "ForBuyInt")
            if sale is not None:
                amount = sale.implicit if sale.implicit is not None else at(sale, "value")
                if amount is None or amount.kind != "number" or amount.value != 0:
                    return refuse("Shop items are not deleted.")
            record_key = obj.name
            spans.append((_member_span(self.text, obj.name, record), record.end))
        ids: set[str] = set()
        _defined_ids(element, ids)
        if record is not None:
            _defined_ids(record, ids)
        ids.add(obj.ref)
        ids.add(obj.transform_id)
        if any(self._outside(i, spans) for i in ids if _ID.fullmatch(i)):
            return refuse("Other saved data (attached parts, containers, mods or spawners) refers to this object.")
        prefab_refs = at(obj.object, "es3Prefab", "refs")
        inner = ({v.value for v in prefab_refs.props.values() if v.kind == "string"}
                 if prefab_refs is not None and prefab_refs.kind == "object" else set())
        inside = Counter(m for s, e in spans for m in _PARENT.findall(self.text, s, e))
        if any(self.parent_counts[i] - inside[i] for i in inner):
            return refuse("Other saved objects are attached to this object.")
        name_pattern = re.compile(re.escape(obj.name) + r"(?!\d)")
        plain_out = self.text.count(obj.name) - sum(self.text.count(obj.name, s, e) for s, e in spans)
        if plain_out and len(name_pattern.findall(self.text)) - sum(
                len(name_pattern.findall(self.text, s, e)) for s, e in spans):
            return refuse("Other saved data (mods, spawners or logs) mentions this object by name.")
        for encoded in _encoded_names(obj.name):
            if self.text.count(encoded) - sum(self.text.count(encoded, s, e) for s, e in spans):
                return refuse("Other saved data (for example Apocapocket slots) mentions this object by an encoded name.")
        distance = self.distance(obj)
        if distance is None:
            return refuse("The saved player position or this object's position cannot be resolved.")
        if distance < self.radius:
            return refuse(f"Within {self.radius:g} m of the player ({distance:.0f} m).")
        return Candidate(obj, array, kind, None, record_key)

    def distance(self, obj: SavedObject) -> float | None:
        """Straight-line 3D distance from the saved player, in meters (world units)."""
        point = self.world.position(obj.transform) if obj.transform is not None else None
        if point is None or self.player is None:
            return None
        return math.dist((point["x"], point["y"], point["z"]),
                         (self.player["x"], self.player["y"], self.player["z"]))

    def reason(self, ref: str) -> str | None:
        candidate = self.candidates.get(ref)
        return "This object is not in the saved object lists." if candidate is None else candidate.reason


def apply_deletes(text: str, refs) -> str:
    """Delete each object's array entry and own record; verify the result or raise."""
    refs = set(refs)
    if not refs:
        return text
    if not CLEANUP_WRITES_ENABLED:
        raise ValueError(CLEANUP_DISABLED_REASON)
    tree = parse(text)
    # Staging enforces the chosen radius; the write re-checks at the minimum radius as a floor.
    planner = DeletePlanner(text, tree, MIN_RADIUS)
    chosen = []
    for ref in refs:
        reason = planner.reason(ref)
        if reason:
            name = planner.candidates[ref].obj.name if ref in planner.candidates else ref
            raise ValueError(f"{name}: {reason}")
        chosen.append(planner.candidates[ref])
    cuts = []
    for array in ARRAYS:
        node = at(tree, array, "value", "array")
        deleted = {c.obj.index for c in chosen if c.array == array}
        if deleted:
            cuts += _removal_spans([(item.start, item.end) for item in node.items], deleted)
    members = [(key, value) for key, value in tree.props.items()]
    keys = {c.record_key for c in chosen if c.record_key}
    if keys:
        spans = [(_member_span(text, key, value), value.end) for key, value in members]
        cuts += _removal_spans(spans, {i for i, (key, _) in enumerate(members) if key in keys})
    result = text
    for start, end in sorted(cuts, reverse=True):
        result = result[:start] + result[end:]
    check = parse(result)
    world = WorldTransforms(check)
    before = WorldTransforms(tree)
    remaining = {o.ref for o in world.items + world.cars}
    expected = {o.ref for o in before.items + before.cars} - refs
    if refs & remaining or remaining != expected:
        raise ValueError("The deletion did not verify after editing; nothing was written.")
    if set(check.props) != {key for key, _ in members} - keys:
        raise ValueError("Unrelated saved records changed during deletion; nothing was written.")
    left = Counter(_ID.findall(result))
    if any(left[c.obj.ref] for c in chosen):
        raise ValueError("A deleted object is still referenced; nothing was written.")
    return result
