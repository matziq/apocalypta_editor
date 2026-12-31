"""Staged, validated edits and bulk operations for the native interface."""

from __future__ import annotations

import math
from collections.abc import Mapping

from bulk_actions import (all_vehicles, maximize_items, maximize_player, stage_fixed_targets, stage_vehicle,
                          top_off_consumables)
from es3_document import inspect_document
from es3_parser import at
from es3_scalars import _validate
from es3_world import OwnedKeys
from field_views import describe_fields


class EditorModel:
    def __init__(self, content: bytes, document=None, *, owned: OwnedKeys = frozenset()):
        self.content = content
        text = content.decode("utf-8")
        # Reuse a document already inspected from exactly these bytes (open or save gate).
        self.document = document if document is not None and document.text == text else inspect_document(text)
        self.fields = describe_fields(self.document)
        self.by_id = {field["id"]: field for field in self.fields}
        self.scalars = {field.id: field for field in self.document.fields}
        self.drafts: dict[str, str | bool | tuple] = {}
        self._planner = None
        self._delete_planner = None
        self.owned = owned
        world = self.document.world
        self._identities = {
            obj.ref: (obj.ref, obj.name) for obj in world.items + world.cars
            if isinstance(obj.ref, str) and obj.ref.strip() and world.ref_counts[obj.ref] == 1
            and (name := at(obj.object, "name")) is not None and name.kind == "string" and obj.name.strip()
        }

    @classmethod
    def from_source(cls, source) -> EditorModel:
        return cls(source.content, source.document, owned=source.owned)

    def can_mark_owned(self, ref: str | None) -> bool:
        return ref in self._identities

    def ownership_keys(self, refs) -> OwnedKeys:
        try:
            return frozenset(self._identities[ref] for ref in refs)
        except KeyError as exc:
            raise ValueError("An Owned mark needs a unique saved reference and an exact instance name.") from exc

    def is_owned(self, ref: str | None) -> bool:
        return self._identities.get(ref) in self.owned

    def deletion_lock(self, ref: str | None) -> str | None:
        """Name the manually marked object that prevents deleting this object or group."""
        if not self.owned:
            return None
        if self.is_owned(ref):
            return self._identities[ref][1]
        candidate = self.delete_planner.candidates.get(ref)
        return candidate.group.owned_by if candidate and candidate.group else None

    def set_owned(self, owned: OwnedKeys) -> int:
        """Apply persisted marks immediately, canceling only conflicting deletion drafts."""
        self.owned = owned
        if self._delete_planner is None:
            return 0
        self._delete_planner.set_owned(owned)
        return self._drop_blocked_deletes()

    def stage(self, identifier: str, value: str | bool) -> None:
        if identifier not in self.by_id or self.by_id[identifier]["type"] in ("move", "delete"):
            raise ValueError(f"Editing {identifier} is not supported.")
        if not isinstance(value, (str, bool)):
            raise ValueError("A draft must be text or a boolean.")
        self.drafts[identifier] = value

    @property
    def delete_planner(self):
        if self._delete_planner is None:
            from es3_delete import DEFAULT_RADIUS, DeletePlanner
            self._delete_planner = DeletePlanner(self.document.text, self.document.tree,
                                                 radius=getattr(self, "delete_radius", DEFAULT_RADIUS),
                                                 owned=self.owned)
        return self._delete_planner

    def set_delete_radius(self, radius: float) -> None:
        """Change the player protection radius; marks now inside it are dropped."""
        from es3_delete import MAX_RADIUS, MIN_RADIUS
        radius = float(radius)
        if not MIN_RADIUS <= radius <= MAX_RADIUS:
            raise ValueError(f"The protection radius must be {MIN_RADIUS:g} to {MAX_RADIUS:g} units.")
        self.delete_radius = radius
        if self._delete_planner is not None:
            self._delete_planner.set_radius(radius)
        self._drop_blocked_deletes()

    def _drop_blocked_deletes(self) -> int:
        planner = self.delete_planner
        dropped = []
        for ref in self.staged_deletes():
            candidate = planner.candidates.get(ref)
            overridden = self.drafts.get(f"delete:{ref}") == "override"
            if candidate is None or candidate.hard or (candidate.soft and not overridden):
                dropped.append(ref)
        self.unstage_deletes(dropped)
        return len(dropped)

    def stage_deletes(self, refs, override: bool = False) -> tuple[int, list[str]]:
        """Mark world objects (with their attached group) for deletion; return (marked, refusals).

        override=True knowingly accepts overridable protections (radius, vehicle, attached parts,
        owned mod keys); hard blocks are always refused. The approval is stored per group root and
        re-checked when saving.
        """
        import es3_delete
        from es3_delete import DELETE_PREFIX
        if not es3_delete.CLEANUP_WRITES_ENABLED:
            return 0, [es3_delete.CLEANUP_DISABLED_REASON]
        marked, refused, done = 0, [], set()
        for ref in refs:
            candidate = self.delete_planner.candidates.get(ref)
            name = candidate.obj.name if candidate else ref
            if candidate is None or candidate.hard or candidate.group is None:
                refused.append(f"{name}: {self.delete_planner.reason(ref)}")
                continue
            if candidate.soft and not override:
                refused.append(f"{name}: {candidate.reason}")
                continue
            root = candidate.root_ref
            if root in done or self.drafts.get(DELETE_PREFIX + root) in (True, "override"):
                continue
            member_refs = {m.ref for m in candidate.group.members}
            edited = any(key.startswith((f"item:{r}:", f"vehicle:{r}:")) or key == f"move:{r}"
                         for key in self.drafts for r in member_refs)
            if edited:
                refused.append(f"{name}: reset its other edits first.")
                continue
            identifier = DELETE_PREFIX + root
            self.by_id[identifier] = {
                "id": identifier, "type": "delete", "label": f"Delete {candidate.group.root.name}",
                "value": False, "help": "Removes this object and its attached parts when the save is written."}
            self.drafts[identifier] = "override" if candidate.soft else True
            done.add(root)
            marked += 1
        return marked, refused

    def unstage_deletes(self, refs) -> None:
        from es3_delete import DELETE_PREFIX
        planner = self.delete_planner
        for ref in refs:
            candidate = planner.candidates.get(ref)
            for key in {ref, candidate.root_ref if candidate else ref}:
                self.drafts.pop(DELETE_PREFIX + str(key), None)

    def staged_deletes(self) -> set[str]:
        """Group root references marked for deletion."""
        from es3_delete import DELETE_PREFIX
        return {key.removeprefix(DELETE_PREFIX) for key, value in self.drafts.items()
                if key.startswith(DELETE_PREFIX) and value in (True, "override")}

    def marked_for_deletion(self, ref: str) -> bool:
        """Whether this object is deleted at save (itself or as part of a marked group)."""
        if self._delete_planner is None:
            return False
        candidate = self._delete_planner.candidates.get(ref)
        return candidate is not None and self.drafts.get(f"delete:{candidate.root_ref}") in (True, "override")

    @property
    def move_planner(self):
        if self._planner is None:
            from es3_move import MovePlanner
            self._planner = MovePlanner(self.document.tree, self.document.world)
        return self._planner

    def _planner_object(self, item):
        items = self.move_planner.world.items
        index = item.object.index
        obj = items[index] if 0 <= index < len(items) else None
        if obj is None or obj.ref != item.object.ref or obj.name != item.object.name:
            return None
        return obj

    def move_reason(self, item) -> str | None:
        if self.marked_for_deletion(item.object.ref):
            return "Unmark this object for deletion first."
        obj = self._planner_object(item)
        return "This item is not a saved world item." if obj is None else self.move_planner.reason(obj)

    def staged_move(self, item):
        from es3_move import MOVE_PREFIX
        return self.drafts.get(MOVE_PREFIX + str(item.object.ref))

    def stage_move(self, item) -> tuple[float, float, float]:
        """Stage moving an existing loose item next to the player; never creates an object."""
        from es3_move import MOVE_PREFIX
        reason = self.move_reason(item)
        if reason:
            raise ValueError(reason)
        identifier = MOVE_PREFIX + item.object.ref
        if identifier in self.drafts:
            return self.drafts[identifier]
        slot = sum(key.startswith(MOVE_PREFIX) for key in self.drafts)
        target = self.move_planner.target(slot)
        current = self.document.world.position(item.object.transform)
        self.by_id[identifier] = {
            "id": identifier, "type": "move", "label": f"Move {item.object.name} near player",
            "value": tuple(current[axis] for axis in ("x", "y", "z")),
            "help": "Moves this existing item next to the saved player when the save is written.",
        }
        self.drafts[identifier] = target
        return target

    def read(self, field: Mapping) -> dict:
        identifier = field["id"]
        if field["type"] in ("move", "delete"):
            return {"invalid": False, "value": self.drafts.get(identifier, field["value"])}
        if identifier not in self.drafts:
            return {"invalid": False, "value": field["value"]}
        value = self.drafts[identifier]
        try:
            if field["type"] == "bool":
                if type(value) is not bool:
                    raise ValueError("Choose true or false.")
            else:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Enter a number.")
                value = float(value)
                if not math.isfinite(value):
                    raise ValueError("Enter a finite number.")
                if field["type"] == "int" and value.is_integer():
                    value = int(value)
            _validate(self.scalars[identifier], value)
            return {"invalid": False, "value": value}
        except ValueError as exc:
            return {"invalid": True, "error": str(exc)}

    def changes(self) -> dict:
        result = {}
        for identifier in self.drafts:
            field = self.by_id[identifier]
            state = self.read(field)
            if state["invalid"]:
                raise ValueError(f'{field["label"]}: {state["error"]}')
            if state["value"] != field["value"]:
                result[identifier] = state["value"]
        return result

    def _write(self, field: Mapping, value: int | float) -> None:
        self.stage(field["id"], str(value))

    def _validate_target(self, field: Mapping, value: int | float) -> None:
        _validate(self.scalars[field["id"]], value)

    def maximize_player(self, targets: Mapping[str, int]) -> dict:
        return maximize_player(self.fields, self.read, self._write, self._validate_target, targets)

    def _bulk_fields(self):
        if not self.staged_deletes():
            return self.fields
        return [field for field in self.fields
                if not field["id"].startswith(("item:", "vehicle:"))
                or not self.marked_for_deletion(field["id"].split(":", 2)[1])]

    def maximize_items(self, targets: Mapping[str, int]) -> dict:
        items = [{"fieldIds": [field.id for field in item.fields], "readOnlyFields": item.readonly}
                 for item in self.document.items]
        result = maximize_items(items, self._bulk_fields(), self.read, self._write, self._validate_target, targets)
        result["staged"] += stage_fixed_targets(self.fields, self.read, self._write, self._validate_target)["staged"]
        return result

    def vehicle_action(self, vehicle_id: str | None, action: str, targets: Mapping[str, int]) -> dict:
        fields = self._bulk_fields()
        vehicles = [{"id": vehicle.id, "name": vehicle.name,
                     "fieldIds": [field.id for field in vehicle.fields]}
                    for vehicle in self.document.vehicles]
        if vehicle_id is None:
            if action != "both":
                raise ValueError("Select a vehicle.")
            result = all_vehicles(vehicles, fields, self.read, self._write, self._validate_target, targets)
            consumables = top_off_consumables(fields, self.read, self._write, self._validate_target, targets)
            result["staged"] += consumables["staged"]
            result["skippedInvalid"] += consumables["skippedInvalid"]
            fixed = stage_fixed_targets(self.fields, self.read, self._write, self._validate_target)
            result["staged"] += fixed["staged"]
            result["skippedInvalid"] += len(fixed["skipped"])
            return result
        vehicle = next((entry for entry in vehicles if entry["id"] == vehicle_id), None)
        if vehicle is None:
            raise ValueError("Select a valid vehicle.")
        return stage_vehicle(vehicle, fields, action, self.read, self._write, self._validate_target, targets)
