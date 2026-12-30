"""Staged, validated edits and bulk operations for the native interface."""

from __future__ import annotations

import math
from collections.abc import Mapping

from bulk_actions import all_vehicles, maximize_items, maximize_player, stage_vehicle, top_off_consumables
from es3_document import inspect_document
from es3_scalars import _validate
from field_views import describe_fields


class EditorModel:
    def __init__(self, content: bytes):
        self.content = content
        self.document = inspect_document(content.decode("utf-8"))
        self.fields = describe_fields(self.document)
        self.by_id = {field["id"]: field for field in self.fields}
        self.scalars = {field.id: field for field in self.document.fields}
        self.drafts: dict[str, str | bool | tuple] = {}
        self._planner = None

    def stage(self, identifier: str, value: str | bool) -> None:
        if identifier not in self.by_id or self.by_id[identifier]["type"] in ("move", "delete"):
            raise ValueError(f"Editing {identifier} is not supported.")
        if not isinstance(value, (str, bool)):
            raise ValueError("A draft must be text or a boolean.")
        self.drafts[identifier] = value

    @property
    def delete_planner(self):
        if getattr(self, "_delete_planner", None) is None:
            from es3_delete import DEFAULT_RADIUS, DeletePlanner
            self._delete_planner = DeletePlanner(self.content.decode("utf-8"),
                                                 radius=getattr(self, "delete_radius", DEFAULT_RADIUS))
        return self._delete_planner

    def set_delete_radius(self, radius: float) -> None:
        """Change the player protection radius; marks now inside it are dropped."""
        from es3_delete import MAX_RADIUS, MIN_RADIUS
        radius = float(radius)
        if not MIN_RADIUS <= radius <= MAX_RADIUS:
            raise ValueError(f"The protection radius must be {MIN_RADIUS:g} to {MAX_RADIUS:g} units.")
        self.delete_radius = radius
        self._delete_planner = None
        self.unstage_deletes([ref for ref in self.staged_deletes() if self.delete_planner.reason(ref)])

    def stage_deletes(self, refs) -> tuple[int, list[str]]:
        """Mark existing world objects for deletion; return (marked, refusals)."""
        import es3_delete
        from es3_delete import DELETE_PREFIX
        if not es3_delete.CLEANUP_WRITES_ENABLED:
            return 0, [es3_delete.CLEANUP_DISABLED_REASON]
        marked, refused = 0, []
        for ref in refs:
            candidate = self.delete_planner.candidates.get(ref)
            reason = self.delete_planner.reason(ref)
            name = candidate.obj.name if candidate else ref
            edited = any(key.startswith((f"item:{ref}:", f"vehicle:{ref}:", f"move:{ref}"))
                         for key in self.drafts)
            if reason or edited:
                refused.append(f"{name}: {reason or 'reset its other edits first.'}")
                continue
            identifier = DELETE_PREFIX + ref
            self.by_id[identifier] = {
                "id": identifier, "type": "delete", "label": f"Delete {name}", "value": False,
                "help": "Removes this object from the world when the save is written."}
            self.drafts[identifier] = True
            marked += 1
        return marked, refused

    def unstage_deletes(self, refs) -> None:
        from es3_delete import DELETE_PREFIX
        for ref in refs:
            self.drafts.pop(DELETE_PREFIX + ref, None)

    def staged_deletes(self) -> set[str]:
        from es3_delete import DELETE_PREFIX
        return {key.removeprefix(DELETE_PREFIX) for key, value in self.drafts.items()
                if key.startswith(DELETE_PREFIX) and value is True}

    @property
    def move_planner(self):
        if self._planner is None:
            from es3_move import MovePlanner
            from es3_parser import parse
            self._planner = MovePlanner(parse(self.content.decode("utf-8")), None)
        return self._planner

    def _planner_object(self, item):
        items = self.move_planner.world.items
        index = item.object.index
        obj = items[index] if 0 <= index < len(items) else None
        if obj is None or obj.ref != item.object.ref or obj.name != item.object.name:
            return None
        return obj

    def move_reason(self, item) -> str | None:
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

    def maximize_items(self, targets: Mapping[str, int]) -> dict:
        items = [{"fieldIds": [field.id for field in item.fields], "readOnlyFields": item.readonly}
                 for item in self.document.items]
        return maximize_items(items, self.fields, self.read, self._write, self._validate_target, targets)

    def vehicle_action(self, vehicle_id: str | None, action: str, targets: Mapping[str, int]) -> dict:
        vehicles = [{"id": vehicle.id, "name": vehicle.name,
                     "fieldIds": [field.id for field in vehicle.fields]}
                    for vehicle in self.document.vehicles]
        if vehicle_id is None:
            if action != "both":
                raise ValueError("Select a vehicle.")
            result = all_vehicles(vehicles, self.fields, self.read, self._write, self._validate_target, targets)
            consumables = top_off_consumables(self.fields, self.read, self._write, self._validate_target, targets)
            result["staged"] += consumables["staged"]
            result["skippedInvalid"] += consumables["skippedInvalid"]
            return result
        vehicle = next((entry for entry in vehicles if entry["id"] == vehicle_id), None)
        if vehicle is None:
            raise ValueError("Select a valid vehicle.")
        return stage_vehicle(vehicle, self.fields, action, self.read, self._write, self._validate_target, targets)
