"""Move an existing loose world item next to the saved player (never spawns or duplicates).

Evidence (game build 27533858): ES3's ``ES3Type_Transform`` restores ``localPosition`` and
``ES3Type_Rigidbody`` then restores the Rigidbody's world ``position``/``rotation``. Loose items
are root GameObjects whose single, non-kinematic Rigidbody pose equals the Transform pose, so a
move rewrites both positions to the same target and leaves every other byte unchanged.
"""

from __future__ import annotations

import math
from collections import Counter

from es3_parser import Node, at, parse
from es3_world import SavedObject, WorldTransforms

MOVE_PREFIX = "move:"
POSE_TOLERANCE = 1e-3
# Spread several moved items around the player so they do not overlap when they settle.
ANGLES = (0, 30, -30, 60, -60, 90, -90, 120, -120, 150, -150, 180)
BASE_DISTANCE = 1.5
RING_STEP = 1.0
# The saved player root sits about 0.8 above the ground near the player in inspected saves;
# items start above it and settle under game physics.
DROP_HEIGHT = 0.5


def _value(node: Node | None):
    return node.value if node is not None else None


def _vector(node: Node | None, keys: str) -> tuple[Node, ...] | None:
    if node is None or node.kind != "object" or set(node.props) - set(keys) - {"__type"}:
        return None
    nodes = tuple(at(node, key) for key in keys)
    if any(n is None or n.kind != "number" or n.implicit is not None or not math.isfinite(n.value)
           for n in nodes):
        return None
    return nodes


def _scalar(node: Node | None):
    if node is None:
        return None
    named = at(node, "value")
    if node.implicit is not None and named is not None:
        return None
    return node.implicit if node.implicit is not None else named


class MovePlanner:
    """Decide which saved items may be moved and where the player is."""

    def __init__(self, tree: Node, world: WorldTransforms | None = None):
        self.tree = tree
        self.world = world or WorldTransforms(tree)
        self.player_error = None
        self.player: dict[str, float] | None = None
        self.forward = (0.0, 1.0)
        self._player()
        records = [at(tree, "Player", "value", "objs", "Player")] + [
            obj.object for obj in self.world.items + self.world.cars]
        self.referenced = Counter()
        for record in records:
            refs = at(record, "es3Prefab", "refs")
            if refs is not None and refs.kind == "object":
                self.referenced.update(node.value for node in refs.props.values() if node.kind == "string")
        self.parents = Counter(obj.parent_ref for obj in self.world.items + self.world.cars if obj.parent_ref)

    def _player(self) -> None:
        world = self.world
        transform = world.player_transform
        if transform is None or world.player_id is None:
            self.player_error = "The saved player position is not uniquely resolved."
            return
        parent = at(transform, "parent")
        if parent is None or parent.kind != "null":
            self.player_error = "The saved player is attached to another object."
            return
        in_car = at(self.tree, "PlayerInCar", "value")
        flag = _scalar(in_car)
        if _value(at(in_car, "__type")) != "int" or flag is None or flag.kind != "number" or flag.value != 0:
            self.player_error = "The save does not prove the player is on foot (PlayerInCar is not 0)."
            return
        position = world.position(transform)
        rotation = _vector(at(transform, "localRotation"), "xyzw")
        if position is None or rotation is None:
            self.player_error = "The saved player position or rotation is unresolved."
            return
        x, y, z, w = (n.value for n in rotation)
        if abs(math.hypot(x, y, z, w) - 1) > 0.001:
            self.player_error = "The saved player rotation is not a valid rotation."
            return
        fx, fz = 2 * (x * z + w * y), 1 - 2 * (x * x + y * y)
        length = math.hypot(fx, fz)
        if length < 1e-6:
            self.player_error = "The saved player facing is vertical; no horizontal direction exists."
            return
        self.player = position
        self.forward = (fx / length, fz / length)

    def poses(self, obj: SavedObject) -> tuple[tuple[Node, ...], tuple[Node, ...]] | str:
        """Return the Transform and Rigidbody position nodes, or why the item cannot move."""
        world = self.world
        if reason := world.pocket_block(obj):
            return reason
        if self.player_error:
            return self.player_error
        if obj.parent_state != "root":
            return "Only loose world items can be moved; this item is attached, stored, or equipped."
        if (not isinstance(obj.ref, str) or world.ref_counts[obj.ref] != 1
                or not isinstance(obj.transform_id, str)
                or world.transforms.get(obj.transform_id) is not obj.transform):
            return "This item's saved identity is not unique."
        own = Counter()
        refs = at(obj.object, "es3Prefab", "refs")
        if refs is not None and refs.kind == "object":
            own.update(node.value for node in refs.props.values() if node.kind == "string")
        external = any(self.referenced[key] - own[key] for key in (obj.ref, obj.transform_id))
        if self.parents[obj.transform_id] or external:
            return "Other saved objects are attached to or reference this item."
        if _value(at(obj.object, "active")) is not True:
            return "Inactive items are not moved."
        record = at(self.tree, obj.name, "value", "objs")
        for_sale = _scalar(at(record, "ForBuyInt"))
        if at(record, "ForBuyInt") is not None and (for_sale is None or for_sale.kind != "number"
                                                    or for_sale.value != 0):
            return "Shop items are not moved."
        components = at(obj.object, "components")
        bodies = [c for c in components.items if "Rigidbody" in str(_value(at(c, "__type")))]
        transforms = [c for c in components.items if _value(at(c, "__type")) == "Transform"]
        if len(transforms) != 1 or len(bodies) != 1:
            return "This item does not have exactly one Transform and one Rigidbody."
        body = bodies[0]
        if _value(at(body, "goID")) != obj.ref or _value(at(body, "isKinematic")) is not False:
            return "This item's physics body is locked or not linked to it."
        local = _vector(at(obj.transform, "localPosition"), "xyz")
        saved = _vector(at(body, "position"), "xyz")
        local_q = _vector(at(obj.transform, "localRotation"), "xyzw")
        saved_q = _vector(at(body, "rotation"), "xyzw")
        if None in (local, saved, local_q, saved_q):
            return "This item's saved position is incomplete."
        same = math.dist([n.value for n in local], [n.value for n in saved]) <= POSE_TOLERANCE
        rot = min(math.dist([n.value for n in local_q], [s * n.value for n in saved_q]) for s in (1, -1))
        if not same or rot > POSE_TOLERANCE:
            return "This item's physics pose differs from its Transform; the move is not proven safe."
        return local, saved

    def reason(self, obj: SavedObject) -> str | None:
        result = self.poses(obj)
        return result if isinstance(result, str) else None

    def target(self, slot: int) -> tuple[float, float, float]:
        if self.player is None:
            raise ValueError(self.player_error or "The player position is unresolved.")
        ring, index = divmod(slot, len(ANGLES))
        angle = math.radians(ANGLES[index])
        fx, fz = self.forward
        dx = fx * math.cos(angle) + fz * math.sin(angle)
        dz = -fx * math.sin(angle) + fz * math.cos(angle)
        distance = BASE_DISTANCE + ring * RING_STEP
        return tuple(round(value, 4) for value in (
            self.player["x"] + dx * distance, self.player["y"] + DROP_HEIGHT, self.player["z"] + dz * distance))


def _number(value: float) -> str:
    from es3_scalars import _js_number
    return _js_number(value)


def apply_moves(text: str, moves: dict[str, tuple[float, float, float]]) -> str:
    """Rewrite both saved poses of each moved item; fail closed on any doubt."""
    if not moves:
        return text
    tree = parse(text)
    planner = MovePlanner(tree)
    if planner.player_error:
        raise ValueError(planner.player_error)
    by_ref = {obj.ref: obj for obj in planner.world.items if isinstance(obj.ref, str)}
    edits = []
    for ref, target in moves.items():
        obj = by_ref.get(ref)
        if obj is None:
            raise ValueError(f"Item {ref} is no longer in the save.")
        if (len(target) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                    or not math.isfinite(v) for v in target)):
            raise ValueError(f"Invalid move target for {obj.name}.")
        if math.dist((target[0], target[2]), (planner.player["x"], planner.player["z"])) > 10:
            raise ValueError(f"The move target for {obj.name} is not near the player.")
        poses = planner.poses(obj)
        if isinstance(poses, str):
            raise ValueError(f"{obj.name}: {poses}")
        for nodes in poses:
            for node, value in zip(nodes, target):
                edits.append((node.start, node.end, _number(value)))
    result = text
    for start, end, replacement in sorted(edits, reverse=True):
        result = result[:start] + replacement + result[end:]
    check = MovePlanner(parse(result))
    moved = {obj.ref: obj for obj in check.world.items if obj.ref in moves}
    for ref, target in moves.items():
        poses = check.poses(moved[ref])
        if isinstance(poses, str) or any(
                abs(node.value - value) > POSE_TOLERANCE for nodes in poses for node, value in zip(nodes, target)):
            raise ValueError("The moved item did not verify after editing; nothing was written.")
    return result
