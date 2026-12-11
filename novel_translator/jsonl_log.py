"""Append-only JSON-lines logs that rotate by size."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def rotated_path(path: Path, index: int) -> Path:
    """llm_failures.jsonl -> llm_failures.1.jsonl, the most recent old file."""
    return path.with_name(f"{path.stem}.{index}{path.suffix}")


def append_jsonl(path: Path, entry: dict[str, Any], max_bytes: int, backups: int) -> None:
    """Append one entry. Past max_bytes the file moves to .1, .1 to .2 and so on,
    and the oldest beyond `backups` is deleted, so the log never exceeds
    max_bytes * (backups + 1) on disk."""
    line = (json.dumps(entry, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    with _lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = 0
        if size and size + len(line) > max_bytes:
            _rotate(path, backups)
        with path.open("ab") as handle:
            handle.write(line)


def _rotate(path: Path, backups: int) -> None:
    if backups < 1:
        path.unlink(missing_ok=True)
        return
    rotated_path(path, backups).unlink(missing_ok=True)
    for index in range(backups - 1, 0, -1):
        source = rotated_path(path, index)
        if source.exists():
            source.replace(rotated_path(path, index + 1))
    path.replace(rotated_path(path, 1))


def _lock_for(path: Path) -> threading.Lock:
    key = path.resolve()
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())
