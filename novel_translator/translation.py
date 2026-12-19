import json
import threading
import time
import uuid
from typing import Any, Callable

from .chapters import source_path, split_chapter, write_translation
from .config import load_config
from .codex_backend import CodexUsageLimitError, call_codex
from .openrouter import call_openrouter
from .errors import AppError
from .activity_log import log_activity, usage_fields
from .failure_log import log_llm_failure
from .log_context import log_context, update_log_context
from .glossary import glossary_path, glossary_prompt, load_glossary, merge_glossary_entries
from .glossary_strategy import recent_glossary_for_chapter
from .json_store import write_json
from .novel_activity import novel_work
from .llm_schemas import FRAGMENT_REPLACEMENTS_SCHEMA, GLOSSARY_SCHEMA, TRANSLATION_SCHEMA
from .translation_prompts import (
    SHARED_PROMPT_PREFIX,
    build_cached_prefix,
    build_glossary_messages,
    build_invalid_glossary_json_retry_messages,
    build_messages,
    build_missing_glossary_field_retry_messages,
)
from .translation_responses import (
    INCOMPLETE_TRANSLATION_MESSAGE,
    INVALID_GLOSSARY_JSON_MESSAGE,
    INVALID_TRANSLATION_JSON_MESSAGE,
    MISSING_GLOSSARY_FIELD_MESSAGE,
    MISSING_TRANSLATION_FIELD_MESSAGE,
    SOURCE_LANGUAGE_LEFT_MESSAGE,
    apply_fragment_replacements,
    build_fragment_repair_messages,
    build_incomplete_translation_retry_messages,
    build_invalid_translation_json_retry_messages,
    build_missing_translation_field_retry_messages,
    build_repair_messages,
    context_window,
    parse_fragment_replacements,
    parse_glossary_response,
    parse_translation_response,
    response_message_content,
)
state_lock = threading.Lock()
TRANSLATION_JSON_RETRIES = 2
RATE_LIMIT_RETRY_DELAY_SECONDS = 15
# Any other failed request waits 30s, then 60s, before it is sent again: long
# enough for an overloaded server or a dropped connection to recover.
REQUEST_RETRY_DELAY_SECONDS = 30
# Flex requests that find no capacity are retried with growing waits, for up
# to FLEX_CAPACITY_WAIT_SECONDS in all, before the chapter fails.
FLEX_CAPACITY_RETRY_DELAYS = (30, 60, 120, 240, 300)
FLEX_CAPACITY_WAIT_SECONDS = 30 * 60
FLEX_CAPACITY_EXHAUSTED_MESSAGE = "Flex capacity stayed unavailable"

def configured_api_call(
    call_api: Any,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    provider: str = "",
    backend: str = "openrouter",
    codex_model: str = "",
    output_schema: dict[str, Any] | None = None,
    codex_cache_key: str = "",
    reasoning_effort: str = "none",
    codex_fast_mode: bool = False,
    service_tier: str = "default",
    should_abort: Callable[[], bool] | None = None,
    cache_prefix: str | None = None,
) -> dict[str, Any]:
    """Send one request, waiting out a Flex capacity shortage before giving up.

    codex_cache_key also keys OpenRouter's prompt cache. cache_prefix is the
    start of the system message to cache explicitly, "" for no caching, or
    None to leave caching to the provider; see call_openrouter.
    """

    def send() -> dict[str, Any]:
        return _configured_api_call(
            call_api,
            api_key,
            model,
            messages,
            provider,
            backend,
            codex_model,
            output_schema,
            codex_cache_key,
            reasoning_effort,
            codex_fast_mode,
            service_tier,
            cache_prefix,
        )

    if service_tier != "flex" or backend != "openrouter" or call_api is not call_openrouter:
        return send()
    waited = 0
    attempt = 0
    while True:
        try:
            return send()
        except AppError as exc:
            if not is_flex_capacity_error(str(exc)):
                raise
            delay = FLEX_CAPACITY_RETRY_DELAYS[min(attempt, len(FLEX_CAPACITY_RETRY_DELAYS) - 1)]
            if waited + delay > FLEX_CAPACITY_WAIT_SECONDS:
                # Not retryable, so the outer retry loop does not wait all over again.
                raise AppError(
                    f"{FLEX_CAPACITY_EXHAUSTED_MESSAGE} for {round(waited / 60)} minutes: {exc}",
                    502,
                ) from exc
            log_activity("flex_capacity_wait", seconds=delay, reason=str(exc))
            wait_or_abort(delay, should_abort)
            waited += delay
            attempt += 1


def is_flex_capacity_error(message: str) -> bool:
    """What OpenRouter returns when the Flex tier has no capacity: 429, 502 or 503."""
    return any(is_http_error(message, status) for status in (429, 502, 503))


def wait_or_abort(seconds: float, should_abort: Callable[[], bool] | None) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if should_abort and should_abort():
            raise AppError("Bulk translation aborted.", 409)
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))


def _configured_api_call(
    call_api: Any,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    provider: str = "",
    backend: str = "openrouter",
    codex_model: str = "",
    output_schema: dict[str, Any] | None = None,
    codex_cache_key: str = "",
    reasoning_effort: str = "none",
    codex_fast_mode: bool = False,
    service_tier: str = "default",
    cache_prefix: str | None = None,
) -> dict[str, Any]:
    if call_api is call_openrouter and backend == "codex":
        if output_schema is None:
            raise AppError("Codex requests require an output schema.", 500)
        return call_codex(
            codex_model,
            messages,
            output_schema,
            codex_cache_key,
            reasoning_effort,
            codex_fast_mode,
        )
    if provider and call_api is call_openrouter:
        return call_api(
            api_key,
            model,
            messages,
            provider,
            output_schema=output_schema,
            reasoning_effort=reasoning_effort,
            service_tier=service_tier,
            cache_key=codex_cache_key,
            cache_prefix=cache_prefix,
        )
    if call_api is call_openrouter:
        return call_api(
            api_key,
            model,
            messages,
            output_schema=output_schema,
            reasoning_effort=reasoning_effort,
            service_tier=service_tier,
            cache_key=codex_cache_key,
            cache_prefix=cache_prefix,
        )
    return call_api(api_key, model, messages)


def codex_cache_key(novel: str, workload: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"novel-translator:{workload}:{novel}"))


def require_workload_backend(config: dict[str, Any], workload: str) -> None:
    backend = config[f"{workload}_backend"]
    if backend == "openrouter":
        if not config["openrouter_api_key"]:
            raise AppError("OpenRouter API key is not configured.")
        if not config[f"{workload}_model"] or not config[f"{workload}_provider"]:
            raise AppError(f"Select an OpenRouter {workload} model.")
    if backend == "codex" and not config[f"codex_{workload}_model"]:
        raise AppError(f"Codex {workload} model is not configured.")


def llm_request_payload(model: str, messages: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "model": model,
        "messages": messages,
        "thinking": {"type": "disabled"},
        "temperature": 1,
        "stream": False,
        "response_format": {"type": "json_object"},
    }


def workload_model_label(config: dict[str, Any], workload: str) -> str:
    """The model a workload really calls, as logs should name it."""
    if config[f"{workload}_backend"] == "codex":
        return f"codex:{config[f'codex_{workload}_model']}"
    provider = config.get(f"{workload}_provider", "")
    return f"openrouter:{config[f'{workload}_model']}" + (f" via {provider}" if provider else "")


def log_parse_failure(
    event: str,
    model: str,
    messages: list[dict[str, str]],
    response: Any,
    error: Exception,
) -> None:
    log_llm_failure(event, {"model": model, "messages": messages}, str(error), response=response)


def is_abort_error(error: BaseException) -> bool:
    return isinstance(error, AppError) and str(error) == "Bulk translation aborted."


def is_retryable_translation_request_error(error: AppError) -> bool:
    """Every failed request is sent again, except when retrying cannot help.

    Those are a used-up Codex usage window (waited out elsewhere, or reported
    so the user can wait), Flex capacity that has already been waited on for
    the whole allowance, an abort, and errors raised before anything was sent,
    such as a bad setting. Failures from a server, whatever they say, are
    reported with status 502 or 503.
    """
    if isinstance(error, CodexUsageLimitError) or is_abort_error(error):
        return False
    if str(error).startswith(FLEX_CAPACITY_EXHAUSTED_MESSAGE):
        return False
    return error.status >= 500


def is_rate_limited(message: str) -> bool:
    return is_http_error(message, 429)


def is_http_error(message: str, status: int) -> bool:
    prefixes = (
        f"OpenRouter request failed: HTTP {status}",
        f"Codex request failed: HTTP {status}",
    )
    return any(
        message == prefix or message.startswith(f"{prefix} ")
        for prefix in prefixes
    )


def wait_before_retry(
    error: AppError, retry_index: int, should_abort: Callable[[], bool] | None
) -> None:
    """Wait longer before each retry, so concurrent bulk requests do not hammer a
    service that is already struggling."""
    delay = (
        RATE_LIMIT_RETRY_DELAY_SECONDS
        if is_rate_limited(str(error))
        else REQUEST_RETRY_DELAY_SECONDS
    )
    wait_or_abort(delay * (retry_index + 1), should_abort)


@novel_work
def populate_glossary_for_chapter(
    novel: str,
    filename: str,
    call_api: Any = call_openrouter,
    should_abort: Callable[[], bool] | None = None,
    defer_existing_updates: bool = False,
    deferred_existing_updates: list[dict[str, Any]] | None = None,
    prompt_glossary: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    with log_context(novel=novel, chapter=filename, kind="glossary"):
        try:
            return _populate_glossary_for_chapter(
                novel,
                filename,
                call_api,
                should_abort,
                defer_existing_updates,
                deferred_existing_updates,
                prompt_glossary,
            )
        except Exception as exc:
            if not is_abort_error(exc):
                log_activity("glossary_failed", error=str(exc))
            raise


def _populate_glossary_for_chapter(
    novel: str,
    filename: str,
    call_api: Any,
    should_abort: Callable[[], bool] | None,
    defer_existing_updates: bool,
    deferred_existing_updates: list[dict[str, Any]] | None,
    prompt_glossary: list[dict[str, Any]] | None,
) -> list[dict[str, str]]:
    config = load_config()
    api_key = config["openrouter_api_key"]
    require_workload_backend(config, "glossary")

    original = source_path(novel, filename).read_text(encoding="utf-8")
    title, body = split_chapter(original)

    with state_lock:
        glossary = load_glossary(novel)
    if prompt_glossary is None and config.get("glossary_strategy", "full") == "rolling":
        prompt_glossary = recent_glossary_for_chapter(
            novel, filename, original, glossary
        )
    messages = build_glossary_messages(
        title, body, glossary if prompt_glossary is None else prompt_glossary
    )
    retry_messages = messages
    api_response: dict[str, Any] = {}
    model_label = workload_model_label(config, "glossary")
    started = time.monotonic()
    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)
    try:
        for retry_index in range(TRANSLATION_JSON_RETRIES + 1):
            update_log_context(attempt=retry_index + 1)
            if should_abort and should_abort():
                raise AppError("Bulk translation aborted.", 409)
            try:
                api_response = configured_api_call(
                    call_api,
                    api_key,
                    config["glossary_model"],
                    retry_messages,
                    config["glossary_provider"],
                    config["glossary_backend"],
                    config["codex_glossary_model"],
                    GLOSSARY_SCHEMA,
                    codex_cache_key(novel, "glossary"),
                    config["glossary_reasoning_effort"],
                    config["codex_fast_mode"],
                    config.get("glossary_service_tier", "default"),
                    should_abort=should_abort,
                    # Cache the rules and glossary, not the chapter. The
                    # glossary only grows at its end between chapters, so
                    # each request reads the one before it.
                    cache_prefix=messages[0]["content"],
                )
            except AppError as exc:
                # A cut-off stream is sent again, like a translation request.
                if not is_retryable_translation_request_error(exc) or retry_index == TRANSLATION_JSON_RETRIES:
                    raise
                log_activity("retry", reason=str(exc))
                wait_before_retry(exc, retry_index, should_abort)
                continue
            try:
                updates = parse_glossary_response(api_response)
                break
            except AppError as exc:
                log_parse_failure("glossary_parse_error", model_label, retry_messages, api_response, exc)
                if retry_index == TRANSLATION_JSON_RETRIES:
                    raise
                log_activity("retry", reason=str(exc))
                # Invalid JSON or a missing field is answered with a request to
                # fix it; an answer with no content is asked for again unchanged.
                if INVALID_GLOSSARY_JSON_MESSAGE in str(exc):
                    retry_messages = build_invalid_glossary_json_retry_messages(
                        retry_messages, response_message_content(api_response)
                    )
                elif MISSING_GLOSSARY_FIELD_MESSAGE in str(exc):
                    retry_messages = build_missing_glossary_field_retry_messages(
                        retry_messages, response_message_content(api_response), str(exc)
                    )
    except AppError:
        raise
    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)

    with state_lock:
        current_glossary = load_glossary(novel)
        if defer_existing_updates:
            existing_sources = {
                str(entry.get("source_term", "")).strip()
                for entry in current_glossary
                if str(entry.get("source_term", "")).strip()
            }
            new_updates = []
            existing_updates = []
            for update in updates:
                source_term = str(update.get("source_term", "")).strip()
                if source_term and source_term in existing_sources:
                    existing_updates.append(update)
                else:
                    new_updates.append(update)
            merged = merge_glossary_entries(current_glossary, new_updates)
            if deferred_existing_updates is not None:
                deferred_existing_updates.extend(existing_updates)
        else:
            merged = merge_glossary_entries(current_glossary, updates)
        write_json(glossary_path(novel), merged)
    log_activity(
        "glossary_done",
        model=model_label,
        seconds=round(time.monotonic() - started, 1),
        requests=retry_index + 1,
        terms_returned=len(updates),
        new_terms=len(merged) - len(current_glossary),
        **usage_fields(api_response),
    )
    return merged


@novel_work
def translate_chapter(
    novel: str,
    filename: str,
    call_api: Any = call_openrouter,
    populate_glossary: bool = True,
    should_abort: Callable[[], bool] | None = None,
    defer_existing_glossary_updates: bool = False,
    deferred_existing_glossary_updates: list[dict[str, Any]] | None = None,
    glossary_prompt_entries: list[dict[str, Any]] | None = None,
    on_glossary_ready: Callable[[list[dict[str, Any]]], None] | None = None,
) -> dict[str, Any]:
    """Translate one chapter.

    on_glossary_ready receives the glossary this chapter's translation prompt is
    built from, as soon as it is settled and before the translation request.
    Bulk translation uses it to start the next chapter's glossary step while
    this chapter is still translating, without changing either request.
    """
    with log_context(novel=novel, chapter=filename, kind="translation"):
        try:
            return _translate_chapter(
                novel,
                filename,
                call_api,
                populate_glossary,
                should_abort,
                defer_existing_glossary_updates,
                deferred_existing_glossary_updates,
                glossary_prompt_entries,
                on_glossary_ready,
            )
        except Exception as exc:
            if not is_abort_error(exc):
                log_activity("chapter_failed", error=str(exc))
            raise


def _translate_chapter(
    novel: str,
    filename: str,
    call_api: Any,
    populate_glossary: bool,
    should_abort: Callable[[], bool] | None,
    defer_existing_glossary_updates: bool,
    deferred_existing_glossary_updates: list[dict[str, Any]] | None,
    glossary_prompt_entries: list[dict[str, Any]] | None,
    on_glossary_ready: Callable[[list[dict[str, Any]]], None] | None,
) -> dict[str, Any]:
    config = load_config()
    api_key = config["openrouter_api_key"]
    require_workload_backend(config, "translation")

    original = source_path(novel, filename).read_text(encoding="utf-8")
    title, body = split_chapter(original)

    glossary = (
        populate_glossary_for_chapter(
            novel,
            filename,
            call_api,
            should_abort=should_abort,
            defer_existing_updates=defer_existing_glossary_updates,
            deferred_existing_updates=deferred_existing_glossary_updates,
            prompt_glossary=glossary_prompt_entries,
        )
        if populate_glossary
        else load_glossary(novel)
    )
    messages = build_messages(title, body, glossary)
    if on_glossary_ready is not None:
        on_glossary_ready(glossary)
    retry_messages = messages
    model_label = workload_model_label(config, "translation")
    started = time.monotonic()
    requests_sent = 0
    try:
        for retry_index in range(TRANSLATION_JSON_RETRIES + 1):
            update_log_context(attempt=retry_index + 1)
            if should_abort and should_abort():
                raise AppError("Bulk translation aborted.", 409)
            requests_sent += 1
            try:
                api_response = configured_api_call(
                    call_api,
                    api_key,
                    config["translation_model"],
                    retry_messages,
                    config["translation_provider"],
                    config["translation_backend"],
                    config["codex_translation_model"],
                    TRANSLATION_SCHEMA,
                    codex_cache_key(novel, "translation"),
                    config["translation_reasoning_effort"],
                    config["codex_fast_mode"],
                    config.get("translation_service_tier", "default"),
                    should_abort=should_abort,
                    # The glossary here holds only this chapter's terms, so
                    # no prefix repeats and a cache write would never be read.
                    cache_prefix="",
                )
            except AppError as exc:
                if not is_retryable_translation_request_error(exc) or retry_index == TRANSLATION_JSON_RETRIES:
                    raise
                log_activity("retry", reason=str(exc))
                wait_before_retry(exc, retry_index, should_abort)
                continue
            try:
                parsed = parse_translation_response(api_response, body)
                final_response = api_response
                break
            except AppError as exc:
                log_parse_failure("translation_parse_error", model_label, retry_messages, api_response, exc)
                # Leftover source text has its own repair below.
                if (
                    SOURCE_LANGUAGE_LEFT_MESSAGE in str(exc)
                    or retry_index == TRANSLATION_JSON_RETRIES
                ):
                    raise
                log_activity("retry", reason=str(exc))
                # An answer with no content has nothing to show back, so it is
                # asked for again unchanged; the others are sent back to fix.
                if INCOMPLETE_TRANSLATION_MESSAGE in str(exc):
                    retry_messages = build_incomplete_translation_retry_messages(
                        retry_messages, response_message_content(api_response)
                    )
                elif INVALID_TRANSLATION_JSON_MESSAGE in str(exc):
                    retry_messages = build_invalid_translation_json_retry_messages(
                        retry_messages, response_message_content(api_response)
                    )
                elif MISSING_TRANSLATION_FIELD_MESSAGE in str(exc):
                    retry_messages = build_missing_translation_field_retry_messages(
                        retry_messages, response_message_content(api_response), str(exc)
                    )
    except AppError as exc:
        if SOURCE_LANGUAGE_LEFT_MESSAGE not in str(exc):
            raise
        draft_json = response_message_content(api_response)
        update_log_context(kind="fragment_repair", attempt=1)
        log_activity("retry", reason=str(exc))
        try:
            requests_sent += 1
            fragment_response = configured_api_call(
                call_api,
                api_key,
                config["translation_model"],
                build_fragment_repair_messages(retry_messages, draft_json),
                config["translation_provider"],
                config["translation_backend"],
                config["codex_translation_model"],
                FRAGMENT_REPLACEMENTS_SCHEMA,
                reasoning_effort=config["translation_reasoning_effort"],
                codex_fast_mode=config["codex_fast_mode"],
                service_tier=config.get("translation_service_tier", "default"),
                should_abort=should_abort,
            )
            if should_abort and should_abort():
                raise AppError("Bulk translation aborted.", 409)
            compact_json = apply_fragment_replacements(
                draft_json, parse_fragment_replacements(fragment_response)
            )
            parsed = parse_translation_response(json.loads(compact_json), body)
            final_response = fragment_response
        except (AppError, json.JSONDecodeError) as exc:
            if is_abort_error(exc):
                raise
            log_parse_failure(
                "fragment_repair_parse_error",
                model_label,
                build_fragment_repair_messages(retry_messages, draft_json),
                locals().get("fragment_response"),
                exc,
            )
            repair_messages = build_repair_messages(title, body, draft_json)
            if should_abort and should_abort():
                raise AppError("Bulk translation aborted.", 409)
            update_log_context(kind="full_repair", attempt=1)
            log_activity("retry", reason=str(exc))
            requests_sent += 1
            repair_response = configured_api_call(
                call_api,
                api_key,
                config["translation_model"],
                repair_messages,
                config["translation_provider"],
                config["translation_backend"],
                config["codex_translation_model"],
                TRANSLATION_SCHEMA,
                reasoning_effort=config["translation_reasoning_effort"],
                codex_fast_mode=config["codex_fast_mode"],
                service_tier=config.get("translation_service_tier", "default"),
                should_abort=should_abort,
            )
            try:
                parsed = parse_translation_response(repair_response, body)
                final_response = repair_response
            except AppError as exc:
                log_parse_failure("full_repair_parse_error", model_label, repair_messages, repair_response, exc)
                raise

    with state_lock:
        if should_abort and should_abort():
            raise AppError("Bulk translation aborted.", 409)
        current_glossary = load_glossary(novel)
        output = write_translation(
            novel, filename, parsed["translated_title"], parsed["translated_body"]
        )

    update_log_context(kind="translation", attempt=None)
    log_activity(
        "translation_done",
        model=model_label,
        seconds=round(time.monotonic() - started, 1),
        requests=requests_sent,
        **usage_fields(final_response),
    )
    return {
        "filename": filename,
        "translated": output.read_text(encoding="utf-8"),
        "output_path": str(output),
        "glossary": current_glossary,
    }
