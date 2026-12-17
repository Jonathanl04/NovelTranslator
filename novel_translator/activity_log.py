"""A short record of what translation work happened, in data/logs/activity.jsonl.

One line per event: bulk runs starting and stopping, each chapter's glossary
step and translation finishing (with time taken and tokens), every retry with
its reason, and final failures. Each line is also printed to the server console.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Any

from . import settings
from .jsonl_log import append_jsonl
from .log_context import current_log_context

ACTIVITY_LOG_MAX_BYTES = 5 * 1024 * 1024
ACTIVITY_LOG_BACKUPS = 3
CONSOLE_FIELDS_FIRST = ("novel", "chapter", "kind")


def log_activity(event: str, **fields: Any) -> None:
    """Record an event. Logging problems never interrupt translation."""
    try:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **current_log_context(),
            **{key: value for key, value in fields.items() if value is not None},
        }
        try:
            append_jsonl(
                settings.ACTIVITY_LOG, entry, ACTIVITY_LOG_MAX_BYTES, ACTIVITY_LOG_BACKUPS
            )
        finally:
            _print_console(entry)
    except Exception:
        pass


def usage_fields(response: Any) -> dict[str, int]:
    """Token counts from an OpenRouter- or Codex-shaped response."""
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(usage, dict):
        return {}
    details = usage.get("prompt_tokens_details")
    completion_details = usage.get("completion_tokens_details")
    fields = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "cached_tokens": details.get("cached_tokens") if isinstance(details, dict) else None,
        "cache_write_tokens": details.get("cache_write_tokens") if isinstance(details, dict) else None,
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": (
            completion_details.get("reasoning_tokens")
            if isinstance(completion_details, dict)
            else None
        ),
    }
    return {key: int(value) for key, value in fields.items() if isinstance(value, (int, float))}


def _print_console(entry: dict[str, Any]) -> None:
    time = datetime.fromisoformat(entry["timestamp"]).astimezone().strftime("%H:%M:%S")
    parts = [time, entry["event"]]
    parts += [str(entry[key]) for key in CONSOLE_FIELDS_FIRST if key in entry]
    parts += [
        f"{key}={_console_value(value)}"
        for key, value in entry.items()
        if key not in {"timestamp", "event", *CONSOLE_FIELDS_FIRST}
    ]
    line = " ".join(parts)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(encoding, errors="replace").decode(encoding), flush=True)


def _console_value(value: Any) -> str:
    text = f"{value:.1f}" if isinstance(value, float) else str(value)
    text = " ".join(text.split())
    return text if len(text) <= 160 else f"{text[:157]}..."
