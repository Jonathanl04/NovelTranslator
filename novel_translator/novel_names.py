import json
import threading
from pathlib import Path
from typing import Any, Callable

from .activity_log import log_activity, usage_fields
from .log_context import log_context
from . import settings
from .chapters import safe_segment
from .config import load_config
from .codex_backend import call_codex
from .openrouter import call_openrouter
from .errors import AppError
from .json_store import read_json, write_json
from .novel_activity import novel_work
from .glossary import glossary_prompt, load_glossary
from .llm_schemas import NOVEL_DESCRIPTION_SCHEMA, NOVEL_NAME_SCHEMA
from .source_language import contains_source_language_text


state_lock = threading.Lock()


def novel_metadata_path(novel: str, output_root: Path | None = None) -> Path:
    output_root = output_root or settings.OUTPUT_ROOT
    safe_novel = safe_segment(novel, "novel")
    return output_root / safe_novel / "metadata.json"


def load_novel_display_name(novel: str, output_root: Path | None = None) -> str:
    safe_novel = safe_segment(novel, "novel")
    metadata = read_json(novel_metadata_path(safe_novel, output_root), {})
    if isinstance(metadata, dict):
        translated_name = str(metadata.get("translated_name", "")).strip()
        if translated_name and not contains_source_language_text(translated_name):
            return translated_name
    return safe_novel


def needs_translated_novel_name(novel: str, output_root: Path | None = None) -> bool:
    safe_novel = safe_segment(novel, "novel")
    return (
        contains_source_language_text(safe_novel)
        and load_novel_display_name(safe_novel, output_root) == safe_novel
    )


@novel_work
def ensure_translated_novel_name(
    novel: str,
    output_root: Path | None = None,
    call_api: Any = None,
    should_abort: Callable[[], bool] | None = None,
) -> str:
    with log_context(novel=novel, kind="title"):
        try:
            return _ensure_translated_novel_name(novel, output_root, call_api, should_abort)
        except Exception as exc:
            if not (isinstance(exc, AppError) and str(exc) == "Bulk translation aborted."):
                log_activity("title_failed", error=str(exc))
            raise


def _ensure_translated_novel_name(
    novel: str,
    output_root: Path | None,
    call_api: Any,
    should_abort: Callable[[], bool] | None,
) -> str:
    safe_novel = safe_segment(novel, "novel")
    existing = load_novel_display_name(safe_novel, output_root)
    if existing != safe_novel or not contains_source_language_text(safe_novel):
        return existing

    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)
    response = call_translation_model(build_novel_name_messages(safe_novel), NOVEL_NAME_SCHEMA, call_api)
    translated_name = parse_novel_name_response(response)
    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)
    update_novel_metadata(safe_novel, output_root, translated_name=translated_name)
    log_activity("title_translated", translated_name=translated_name, **usage_fields(response))
    return translated_name


def call_translation_model(
    messages: list[dict[str, str]], schema: dict[str, Any], call_api: Any = None
) -> dict[str, Any]:
    """Send a short structured request to the configured translation model."""
    config = load_config()
    api_key = config["openrouter_api_key"]
    backend = config["translation_backend"]
    if backend == "openrouter":
        if not api_key:
            raise AppError("OpenRouter API key is not configured.")
        if not config["translation_model"] or not config["translation_provider"]:
            raise AppError("Select an OpenRouter translation model.")
    if backend == "codex" and not config["codex_translation_model"]:
        raise AppError("Codex translation model is not configured.")

    call_api = call_api or call_openrouter
    if call_api is call_openrouter and backend == "codex":
        return call_codex(
            config["codex_translation_model"],
            messages,
            schema,
            reasoning_effort=config["translation_reasoning_effort"],
            fast_mode=config["codex_fast_mode"],
        )
    if call_api is call_openrouter:
        return call_api(
            api_key,
            config["translation_model"],
            messages,
            config["translation_provider"],
            output_schema=schema,
            reasoning_effort=config["translation_reasoning_effort"],
            service_tier=config.get("translation_service_tier", "default"),
        )
    return call_api(api_key, config["translation_model"], messages)


def update_novel_metadata(novel: str, output_root: Path | None = None, **fields: str) -> None:
    with state_lock:
        path = novel_metadata_path(novel, output_root)
        metadata = read_json(path, {})
        if not isinstance(metadata, dict):
            metadata = {}
        metadata["name"] = novel
        metadata.update(fields)
        write_json(path, metadata)


def load_novel_description(novel: str, output_root: Path | None = None) -> tuple[str, str]:
    """Return the book's source-language synopsis and its English translation."""
    metadata = read_json(novel_metadata_path(novel, output_root), {})
    if not isinstance(metadata, dict):
        return "", ""
    description = str(metadata.get("description", "")).strip()
    translated = str(metadata.get("translated_description", "")).strip()
    if not description or contains_source_language_text(translated):
        translated = ""
    return description, translated


def needs_translated_description(novel: str, output_root: Path | None = None) -> bool:
    description, translated = load_novel_description(safe_segment(novel, "novel"), output_root)
    return bool(description) and not translated and contains_source_language_text(description)


@novel_work
def ensure_translated_description(
    novel: str,
    output_root: Path | None = None,
    call_api: Any = None,
    should_abort: Callable[[], bool] | None = None,
) -> str:
    with log_context(novel=novel, kind="synopsis"):
        try:
            return _ensure_translated_description(novel, output_root, call_api, should_abort)
        except Exception as exc:
            if not (isinstance(exc, AppError) and str(exc) == "Bulk translation aborted."):
                log_activity("synopsis_failed", error=str(exc))
            raise


def _ensure_translated_description(
    novel: str,
    output_root: Path | None,
    call_api: Any,
    should_abort: Callable[[], bool] | None,
) -> str:
    safe_novel = safe_segment(novel, "novel")
    description, translated = load_novel_description(safe_novel, output_root)
    if translated or not description or not contains_source_language_text(description):
        return translated or description

    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)
    messages = build_description_messages(
        load_novel_display_name(safe_novel, output_root), description, load_glossary(safe_novel)
    )
    response = call_translation_model(messages, NOVEL_DESCRIPTION_SCHEMA, call_api)
    translated = parse_description_response(response)
    if should_abort and should_abort():
        raise AppError("Bulk translation aborted.", 409)
    update_novel_metadata(safe_novel, output_root, translated_description=translated)
    log_activity("synopsis_translated", **usage_fields(response))
    return translated


def build_novel_name_messages(novel: str) -> list[dict[str, str]]:
    user = f"""
Translate this web novel title into concise, natural English.
Preserve meaning and genre flavor. Translate objects, powers, and concepts;
romanize character names only if the title is clearly a personal name.
Do not include Chinese or Korean source-language text.

Return only valid JSON with:
{{
  "translated_name": "English novel title"
}}

Novel title:
{novel}
""".strip()
    return [
        {"role": "system", "content": "You translate web novel titles into English."},
        {"role": "user", "content": user},
    ]


def build_description_messages(
    title: str, description: str, glossary: list[dict[str, Any]]
) -> list[dict[str, str]]:
    # Only the terms that appear keep the prompt short and the names consistent
    # with the chapter translations.
    terms = [entry for entry in glossary if entry.get("source_term") and entry["source_term"] in description]
    user = f"""
Translate this web novel's synopsis into natural, readable English.
Keep its paragraph breaks. Use the glossary's English terms for any term it lists.
Do not include Chinese or Korean source-language text.

Return only valid JSON with:
{{
  "translated_description": "English synopsis"
}}

Novel title: {title}

Glossary:
{glossary_prompt(terms)}

Synopsis:
{description}
""".strip()
    return [
        {"role": "system", "content": "You translate web novel synopses into English."},
        {"role": "user", "content": user},
    ]


def parse_description_response(data: dict[str, Any]) -> str:
    if "choices" in data:
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AppError("Model response did not include synopsis content.", 502) from exc
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AppError("Model message was not valid synopsis JSON.", 502) from exc

    translated = data.get("translated_description")
    if not isinstance(translated, str) or not translated.strip():
        raise AppError("Synopsis JSON is missing translated_description.", 502)
    translated = translated.strip()
    if contains_source_language_text(translated):
        raise AppError("Translated synopsis still contains source-language text.", 502)
    return translated


def parse_novel_name_response(data: dict[str, Any]) -> str:
    if "choices" in data:
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AppError("Model response did not include novel title content.", 502) from exc
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AppError("Model message was not valid novel title JSON.", 502) from exc

    translated_name = data.get("translated_name")
    if not isinstance(translated_name, str) or not translated_name.strip():
        raise AppError("Novel title JSON is missing translated_name.", 502)
    translated_name = translated_name.strip()
    if contains_source_language_text(translated_name):
        raise AppError("Translated novel title still contains source-language text.", 502)
    return translated_name
