"""Details of failed LLM requests and unusable responses, in data/logs/llm_failures.jsonl.

Every entry carries the novel, chapter, request kind and attempt it belongs to
(from log_context) and the backend model that was really called. Entries for
unusable responses keep the full request, which is needed to debug a prompt;
request errors such as timeouts or HTTP 429 do not. Long response text is cut
to its start and end, and the file rotates by size.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import settings
from .jsonl_log import append_jsonl
from .log_context import current_log_context

FAILURE_LOG_MAX_BYTES = 10 * 1024 * 1024
FAILURE_LOG_BACKUPS = 3
RESPONSE_TEXT_LIMIT = 4096


def log_llm_failure(
    event: str,
    request_payload: dict[str, Any],
    error: str,
    response: Any = None,
    raw_response: str | None = None,
) -> None:
    """Log an unusable response, with the full request that produced it."""
    _write(
        {
            "event": event,
            "error": error,
            "model": request_payload.get("model"),
            "request": sanitize_request(request_payload),
            "response": truncate_text_fields(response),
            "raw_response": truncate_text_fields(raw_response),
        }
    )


def log_request_error(
    event: str, error: str, model: str, raw_response: str | None = None
) -> None:
    """Log a request that failed before returning a response (no prompt kept)."""
    _write(
        {
            "event": event,
            "error": truncate_text_fields(error),
            "model": model,
            "raw_response": truncate_text_fields(raw_response),
        }
    )


def _write(fields: dict[str, Any]) -> None:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **current_log_context(),
        **{key: value for key, value in fields.items() if value is not None},
    }
    try:
        append_jsonl(
            settings.LLM_FAILURE_LOG, entry, FAILURE_LOG_MAX_BYTES, FAILURE_LOG_BACKUPS
        )
    except OSError:
        pass


def truncate_text_fields(value: Any, limit: int = RESPONSE_TEXT_LIMIT) -> Any:
    """Cut long strings, anywhere inside value, to their first and last limit/2 characters."""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        half = limit // 2
        omitted = len(value) - 2 * half
        return f"{value[:half]}\n...[{omitted} characters omitted]...\n{value[-half:]}"
    if isinstance(value, dict):
        return {key: truncate_text_fields(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [truncate_text_fields(item, limit) for item in value]
    return value


def sanitize_request(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = dict(payload)
    if "api_key" in sanitized:
        sanitized["api_key"] = "[redacted]"
    headers = sanitized.get("headers")
    if isinstance(headers, dict) and "Authorization" in headers:
        sanitized["headers"] = {**headers, "Authorization": "[redacted]"}
    return sanitized
