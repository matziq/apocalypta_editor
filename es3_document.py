"""Compose the native save engine's scalar, item, vehicle, and world views."""

from __future__ import annotations

from dataclasses import dataclass, field

from es3_move import MOVE_PREFIX, apply_moves
from es3_items import Item, _number, _value, inspect_items
from es3_parser import Node, at, parse
from es3_scalars import Scalar, WRAPPER, inspect_scalars, serialize_fields
from es3_vehicles import Vehicle, inspect_vehicles
from es3_world import OwnedKeys, WorldTransforms

WEAPON_AMMO = frozenset((
    "ammoakms", "ammoakmdrum", "ammoakmtrash", "ammo22pipepistol",
    "ammo22piperevolver", "ammoborzsmg", "ammocrossbow", "ammofolk17",
    "ammom16a1", "ammorochesterm24", "ammorochesterm24chopped",
    "ammoslamberg500", "ammoslamberg500chopped", "ammoslamfireshotgun",
    "ammoredmarkm11", "ammoredmarkm11scoped", "ammo22pipesmg",
))


@dataclass
class Document:
    fields: list[Scalar]
    readonly: list[Scalar | ReadOnly]
    items: list[Item]
    vehicles: list[Vehicle]
    world: WorldTransforms
    # Parsed tree and exact text it came from, so callers can reuse them instead of re-parsing.
    tree: Node | None = field(default=None, repr=False, compare=False)
    text: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ReadOnly:
    id: str
    value: bool | float
    reason: str
    section: str = "player"


def inspect_document(text: str, tree: Node | None = None) -> Document:
    """tree: parse(text) if the caller already has it (it must be the parse of exactly this text)."""
    tree = tree if tree is not None else parse(text)
    fields, scalar_readonly = inspect_scalars(text, tree)
    readonly: list[Scalar | ReadOnly] = list(scalar_readonly)
    globals_node = at(tree, "global")
    if _value(at(globals_node, "__type")) == WRAPPER:
        data = at(globals_node, "value", "objs")
        money = at(data, "Money")
        money_value = money.implicit if money is not None and money.implicit is not None else at(money, "value")
        supported_money = (_value(at(money, "__type")) == "int" and money_value is not None
                           and money_value.kind == "number"
                           and not (money.implicit is not None and at(money, "value") is not None))
        reasons = []
        if not supported_money:
            reasons.append(("Money", "This Money record is not a uniquely represented integer; preserved unchanged."))
        reasons.extend((
            ("Sanity", "This Sanity record is not a plain float; preserved unchanged."),
            ("PlayerHealth", "This PlayerHealth record is not a plain float; preserved unchanged."),
            *((name, "Game-slot copy only. Edit the verified per-key setting in SaveSettings.es3; duplicate scopes are not synchronized.")
              for name in ("automatic_gearbox", "autoclutch", "normalizeinput")),
        ))
        editable = {entry.id for entry in fields}
        for name, reason in reasons:
            if f"global.{name}" in editable:
                continue
            node = at(data, name)
            saved = node.implicit if node is not None and node.implicit is not None else at(node, "value")
            if saved is not None and saved.kind in ("number", "boolean"):
                readonly.append(ReadOnly(f"global.{name}", saved.value, reason))
    world = WorldTransforms(tree)
    items = inspect_items(tree, world)
    vehicles = inspect_vehicles(tree, world, items)
    fields.extend(entry for vehicle in vehicles for entry in vehicle.fields if entry.id.endswith(":fuel"))
    fields.extend(entry for item in items for entry in item.fields)
    weapons = at(tree, "weaponsAmmoInGun")
    if _value(at(weapons, "__type")) == WRAPPER:
        data = at(weapons, "value", "objs")
        if data is not None and data.kind == "object":
            for name, node in data.props.items():
                number = _number(node, "int")
                if number is None or not number.value.is_integer() or not 0 <= number.value <= 2147483647:
                    continue
                if node.implicit is not None and at(node, "value") is not None:
                    raise ValueError(f"Ambiguous value for weaponsAmmoInGun.{name}.")
                fields.append(Scalar(f"weaponsAmmoInGun.{name}", "int", number.value,
                                     number.start, number.end, 0, 2147483647, name in WEAPON_AMMO))
    if not fields and not readonly:
        raise ValueError("No supported Apocalypter fields found. Open SaveGameN.es3 or SaveSettings.es3.")
    return Document(fields, readonly, items, vehicles, world, tree, text)


def serialize_document(text: str, changes: dict, document: Document | None = None,
                       *, owned: OwnedKeys = frozenset()) -> str:
    return serialize_checked(text, changes, document, owned=owned)[0]


def serialize_checked(text: str, changes: dict, document: Document | None = None,
                      *, owned: OwnedKeys = frozenset()) -> tuple[str, Document]:
    """Apply changes and return (edited text, its re-inspected document).

    document: an already inspected document of exactly this text, reused instead of parsing again.
    """
    from es3_delete import DELETE_PREFIX, apply_deletes_checked
    deletes = {key.removeprefix(DELETE_PREFIX) for key, value in changes.items()
               if key.startswith(DELETE_PREFIX) and value in (True, "override")}
    overrides = {key.removeprefix(DELETE_PREFIX) for key, value in changes.items()
                 if key.startswith(DELETE_PREFIX) and value == "override"}
    moves = {key.removeprefix(MOVE_PREFIX): value for key, value in changes.items()
             if key.startswith(MOVE_PREFIX)}
    scalars = {key: value for key, value in changes.items()
               if not key.startswith((MOVE_PREFIX, DELETE_PREFIX))}
    conflicts = (set(moves) | {key.split(":")[1] for key in scalars
                               if key.startswith(("item:", "vehicle:")) and key.count(":") >= 2}) & deletes
    if conflicts:
        raise ValueError("An object marked for deletion also has other edits; reset its edits first.")
    import es3_delete
    if not es3_delete.CLEANUP_WRITES_ENABLED and any(key.startswith(DELETE_PREFIX) for key in changes):
        raise ValueError(es3_delete.CLEANUP_DISABLED_REASON)
    moved = apply_moves(text, moves)
    if document is None or document.text != moved:
        document = inspect_document(moved)
    text = moved
    result = serialize_fields(text, scalars, document.fields)
    edited = set(moves) | {key.split(":")[1] for key in scalars
                           if key.startswith(("item:", "vehicle:")) and key.count(":") >= 2}
    # Nothing else changed the text, so the already parsed tree is exactly this text's tree.
    tree = document.tree if result is document.text or result == document.text else None
    result, checked = apply_deletes_checked(result, deletes, overrides, edited, tree, owned=owned)
    # The round-trip gate inspects the edited text; a deletion's verification parse of exactly it is reused.
    return result, inspect_document(result, checked)
