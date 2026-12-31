"""Read-only decoding of mod save data for ownership and deletion checks.

Formats verified from the decompiled WildWasteland.dll (Wild Wasteland 2):
- ``WildWasteland.Perks.Merchants.v1`` is JSON; ``lastCar`` is the name of the car the
  player last sat in (MerchantPerks reads the game's InCar FSM ``Car`` variable).
- ``Apocapatrol.Patrol`` is Base64 of a BinaryWriter stream (PatrolPersistence.Serialize,
  version 14) followed by the crew delta (PatrolCrewDelta, magic ``WDR2``), which stores
  per patrol car the name of the trailer hitched to it (restored by RestoreHitch on load)
  and ``playerEntered`` (set once the player sits in it; Patrols never removes those cars).
"""

from __future__ import annotations

import base64
import io
import json
import re
import struct
from dataclasses import dataclass, field

from es3_parser import Node, at

PATROL_KEY = "Apocapatrol.Patrol"
MERCHANTS_KEY = "WildWasteland.Perks.Merchants.v1"
CLEANUP_KEY = "WildWasteland.CleanupProtected"
MAGAZINES_KEY = "Apocaunloader.Magazines"
_PATROL_MAGIC, _PATROL_VERSION, _CREW_MAGIC = 1129271361, 14, 844252247


def cleanup_history(tree: Node) -> dict[str, Node]:
    """SaveCleanup uses these names only to exclude matching live objects from cleanup."""
    record = at(tree, CLEANUP_KEY)
    kind, names = at(record, "__type"), at(record, "value")
    if (record is None or set(record.props) != {"__type", "value"} or record.implicit is not None
            or kind.value != "System.String[],mscorlib" or names.kind != "array"
            or any(node.kind != "string" for node in names.items)):
        return {}
    return {node.value: node for node in names.items}


def magazine_history(tree: Node) -> set[str]:
    """Recognize v1 per-gun keys, not inventory slots. Unknown ledger layouts stay blocked."""
    record = at(tree, MAGAZINES_KEY)
    kind, value = at(record, "__type"), at(record, "value")
    if (record is None or set(record.props) != {"__type", "value"} or record.implicit is not None
            or kind.value != "string" or value.kind != "string"):
        return set()
    header, *lines = value.value.split("\n")
    if header != MAGAZINES_KEY + "|1":
        return set()
    claimed, guns = set(), set()
    for line in lines:
        if re.fullmatch(r"C\|[a-zA-Z0-9_]+", line) and line[2:] not in claimed:
            claimed.add(line[2:])
            continue
        match = re.fullmatch(r"M\|((?:[a-zA-Z0-9_.~-]|%[0-9a-fA-F]{2})+)\|([a-zA-Z0-9_]+)\|([0-9]{1,10})\|([01])", line)
        if not match:
            return set()
        name, weapon, rounds, hammer = match.groups()
        if (name in guns or weapon not in claimed or int(rounds) > 2147483647
                or (int(rounds) == 0 and hammer == "1")):
            return set()
        guns.add(name)
    return guns


# PatrolPersistence.ReadCar field order (version 14): s=string, f=float, b=bool, i=int32.
_CAR_FIELDS = (
    ("carName", "s"), ("bodyPrefab", "s"), ("positionX", "f"), ("positionY", "f"), ("positionZ", "f"),
    ("driverPrefab", "s"), ("driverPhase", "s"), ("driverPresent", "b"), ("driverHealth", "f"),
    ("seatedSeconds", "f"), ("passengerPrefab", "s"), ("passengerPresent", "b"),
    ("passengerHealth", "f"), ("ramTargets", "s"), ("playerEntered", "b"), ("farSeconds", "f"),
    ("exploded", "b"), ("cargoKey", "s"), ("suspensionWidth", "f"), ("suspensionHeight", "f"),
    ("templateName", "s"), ("trafficId", "s"), ("trafficSlot", "i"), ("encounterId", "s"),
    ("convoyMember", "b"), ("faction", "s"), ("explodeChance", "f"), ("driverDied", "b"),
    ("driverBailed", "b"), ("explodeRolled", "b"), ("explodeSelected", "b"), ("battleId", "s"),
    ("battleSide", "i"), ("battleSlot", "i"), ("merchantJson", "s"), ("setupOnly", "b"),
)


@dataclass
class PatrolCar:
    name: str
    player_entered: bool
    trailer: str


@dataclass
class ModState:
    last_car: str | None = None
    patrol_cars: list[PatrolCar] | None = None  # None: no patrol data
    patrol_unreadable: bool = False
    patrol_text: str = ""
    owned: dict[str, str] = field(default_factory=dict)  # object name -> why it is the player's

    def entered(self, name: str) -> bool:
        return any(car.name == name and car.player_entered for car in self.patrol_cars or ())


class _Reader:
    def __init__(self, data: bytes):
        self.stream = io.BytesIO(data)
        self.size = len(data)

    def take(self, count: int) -> bytes:
        chunk = self.stream.read(count)
        if len(chunk) != count:
            raise ValueError("truncated")
        return chunk

    def int32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def single(self) -> float:
        return struct.unpack("<f", self.take(4))[0]

    def boolean(self) -> bool:
        value = self.take(1)[0]
        if value > 1:
            raise ValueError("invalid boolean")
        return value == 1

    def string(self) -> str:
        length, shift = 0, 0
        while True:
            byte = self.take(1)[0]
            length |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                break
            if shift > 28:
                raise ValueError("invalid string length")
        return self.take(length).decode("utf-8")


def decode_patrols(data: bytes) -> list[PatrolCar]:
    """Decode the Patrols record exactly; raise ValueError on anything unexpected."""
    reader = _Reader(data)
    read = {"s": reader.string, "f": reader.single, "b": reader.boolean, "i": reader.int32}
    if reader.int32() != _PATROL_MAGIC or reader.int32() != _PATROL_VERSION:
        raise ValueError("unsupported Patrols record")
    reader.string()
    reader.int32()
    count = reader.int32()
    if not 0 <= count <= 1024:
        raise ValueError("invalid car count")
    cars = [{key: read[kind]() for key, kind in _CAR_FIELDS} for _ in range(count)]
    reader.single()
    reader.string()
    reader.string()
    if reader.int32() != _CREW_MAGIC or reader.int32() != count:
        raise ValueError("unsupported crew delta")
    result = []
    for car in cars:
        trailer = reader.string()
        if reader.boolean():
            for _ in range(7):
                if reader.boolean():
                    reader.string(), reader.single(), reader.boolean()
                    reader.single(), reader.single(), reader.single()
        result.append(PatrolCar(car["carName"], car["playerEntered"], trailer))
    if reader.stream.tell() != reader.size:
        raise ValueError("trailing data")
    return result


def read_mod_state(tree: Node) -> ModState:
    state = ModState()
    merchants = at(tree, MERCHANTS_KEY, "value")
    if merchants is not None and merchants.kind == "string":
        try:
            last = json.loads(merchants.value).get("lastCar")
        except (ValueError, AttributeError):
            last = None
        if isinstance(last, str) and last:
            state.last_car = last
            state.owned[last] = "Wild Wasteland records it as the car you last drove (lastCar)."
    node = at(tree, PATROL_KEY, "value")
    if node is not None and node.kind == "string":
        try:
            raw = base64.b64decode(node.value, validate=True)
            state.patrol_text = raw.decode("utf-8", "replace")
            state.patrol_cars = decode_patrols(raw)
        except ValueError:
            state.patrol_unreadable = True
    for car in state.patrol_cars or ():
        if car.trailer and car.name == state.last_car:
            state.owned.setdefault(
                car.trailer, f"Hitched to your car {car.name} (Patrols saved hitch).")
    return state
