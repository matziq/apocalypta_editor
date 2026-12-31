"""Read-only stage timings for a save file (``--timing <save>``); never writes anything."""

from __future__ import annotations

import time
from pathlib import Path


def stage_timings(path: Path) -> list[tuple[str, float]]:
    from editor_model import EditorModel
    from es3_document import inspect_document, serialize_checked
    from es3_parser import decode_save_text, parse
    from storage_primitives import digest, read_bounded

    rows: list[tuple[str, float]] = []

    def timed(name, action):
        start = time.perf_counter()
        result = action()
        rows.append((name, time.perf_counter() - start))
        return result

    content = timed("Read file", lambda: read_bounded(path))
    timed("Hash (SHA-256)", lambda: digest(content))
    text = decode_save_text(content, path.name)
    timed("Parse", lambda: parse(text))
    document = timed("Inspect (parse + fields, items, vehicles)", lambda: inspect_document(text))
    model = timed("Editor model (reuses the opened document)", lambda: EditorModel(content, document))
    timed("World Cleanup planning", lambda: model.delete_planner)
    timed("World Cleanup radius change (150)", lambda: model.set_delete_radius(150))
    timed("Item Map move planning", lambda: model.move_planner)
    timed("Save gate: serialize + re-inspect (in memory)", lambda: serialize_checked(text, {}, document))
    return rows


def report(path: Path) -> str:
    rows = stage_timings(Path(path))
    width = max(len(name) for name, _ in rows)
    lines = [f"Timing for {Path(path).name} ({Path(path).stat().st_size:,} bytes); nothing was written."]
    lines += [f"{name:<{width}}  {seconds:7.2f} s" for name, seconds in rows]
    return "\n".join(lines)
