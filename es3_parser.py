"""Lossless parser for the text-based ES3 PlayMaker save syntax."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

# Modded worlds (extra vehicles, patrols, thumbnails) have produced 16.7 MB saves with
# about 856,000 values; keep generous headroom while still bounding hostile input.
MAX_BYTES = 64 * 1024 * 1024
MAX_SIZE_TEXT = f"{MAX_BYTES // (1024 * 1024)} MiB"
MAX_DEPTH = 150
MAX_NODES = 4_000_000
_SPACE = re.compile(r"[ \t\r\n]*")
# A complete string literal (same scan as the character loop: a backslash escapes any next char).
_STRING = re.compile(r'"[^"\\]*(?:\\[\s\S][^"\\]*)*"')
# Literals containing these need json.loads (escapes) or must be rejected by it (control chars).
_NEEDS_DECODE = re.compile(r'[\\\x00-\x1f]')
_TOKEN = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null", re.ASCII)


@dataclass
class Node:
    kind: str
    start: int
    end: int
    value: Any = None
    props: dict[str, Node] = field(default_factory=dict)
    items: list[Node] = field(default_factory=list)
    implicit: Node | None = None


class ParseError(ValueError):
    """The input is not a safely parseable ES3 text save."""


def decode_save_text(content: bytes, filename: str) -> str:
    """Decode an on-disk save without changing its BOM or line endings."""
    if content and content.count(0) == len(content):
        raise ParseError(
            f"{filename} contains only zero bytes; it has no readable save data. "
            "Keep the original and open a verified backup or cloud copy instead. "
            "If using a .bak file, rename a copy to .es3."
        )
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParseError(f"{filename} is not a UTF-8 text save. Encrypted or binary saves are not supported.") from exc


def parse(text: str) -> Node:
    if not isinstance(text, str) or not text.strip():
        raise ParseError("The save is empty.")
    if len(text.encode("utf-8", errors="surrogatepass")) > MAX_BYTES:
        raise ParseError(f"Save exceeds the {MAX_SIZE_TEXT} limit.")
    pos = 1 if text.startswith("\ufeff") else 0
    count = 0

    def fail(message: str) -> None:
        raise ParseError(f"{message} at character {pos + 1}.")

    def space() -> None:
        nonlocal pos
        pos = _SPACE.match(text, pos).end()

    def value(depth: int) -> Node:
        nonlocal pos, count
        count += 1
        if depth > MAX_DEPTH:
            fail(f"Save nesting exceeds the editor limit of {MAX_DEPTH} levels")
        if count > MAX_NODES:
            fail(f"Save has more than the editor limit of {MAX_NODES:,} values")
        space()
        start = pos
        ch = text[pos:pos + 1]
        if ch == "{":
            pos += 1
            props: dict[str, Node] = {}
            implicit = None
            space()
            if text[pos:pos + 1] != "}":
                while True:
                    space()
                    if text[pos:pos + 1] != '"':
                        fail("Expected a property name")
                    key = value(depth + 1)
                    if key.value in props:
                        fail("Duplicate property")
                    space()
                    if text[pos:pos + 1] != ":":
                        pos += 1
                        fail("Expected a colon")
                    pos += 1
                    child = value(depth + 1)
                    props[key.value] = child
                    space()
                    if key.value == "__type" and text[pos:pos + 1] not in (",", "}"):
                        if child.kind != "string" or implicit is not None:
                            fail("Invalid inline type")
                        implicit = value(depth + 1)
                        space()
                    if text[pos:pos + 1] != ",":
                        break
                    pos += 1
            if text[pos:pos + 1] != "}":
                pos += 1
                fail("Expected closing brace")
            pos += 1
            return Node("object", start, pos, props=props, implicit=implicit)
        if ch == "[":
            pos += 1
            items = []
            space()
            if text[pos:pos + 1] != "]":
                while True:
                    items.append(value(depth + 1))
                    space()
                    if text[pos:pos + 1] != ",":
                        break
                    pos += 1
            if text[pos:pos + 1] != "]":
                pos += 1
                fail("Expected closing bracket")
            pos += 1
            return Node("array", start, pos, items=items)
        if ch == '"':
            literal = _STRING.match(text, pos)
            if literal is not None and not _NEEDS_DECODE.search(text, pos, literal.end()):
                pos = literal.end()
                return Node("string", start, pos, value=text[start + 1:pos - 1])
            pos += 1
            while pos < len(text):
                next_char = text[pos]
                pos += 1
                if next_char == "\\":
                    pos += 1
                    continue
                if next_char == '"':
                    try:
                        decoded = json.loads(text[start:pos])
                    except (ValueError, UnicodeDecodeError):
                        fail("Invalid string")
                    return Node("string", start, pos, value=decoded)
            fail("Unterminated string")
        match = _TOKEN.match(text, pos)
        if not match:
            fail("Expected a value")
        raw = match.group()
        pos = match.end()
        if raw == "null":
            return Node("null", start, pos)
        if raw in ("true", "false"):
            return Node("boolean", start, pos, value=raw == "true")
        return Node("number", start, pos, value=float(raw))

    tree = value(0)
    space()
    if pos != len(text) or tree.kind != "object":
        fail("Expected a single save object")
    return tree


def at(node: Node | None, *keys: str) -> Node | None:
    for key in keys:
        node = node.props.get(key) if node is not None and node.kind == "object" else None
    return node
