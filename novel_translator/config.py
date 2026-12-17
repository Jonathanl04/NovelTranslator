import math
import re
from typing import Any

from . import settings
from .errors import AppError
from .json_store import read_json, write_json

ALLOWED_BACKENDS = {"openrouter", "codex"}
ALLOWED_REASONING_EFFORTS = {"none", "low", "medium", "high"}
ALLOWED_SERVICE_TIERS = {"default", "flex", "priority"}
ALLOWED_GLOSSARY_STRATEGIES = {"full", "rolling"}
DEFAULT_TRANSLATION_CONCURRENCY = 4
MAX_TRANSLATION_CONCURRENCY = 8
# Saved as translation_concurrency to start every translation as soon as its
# glossary step is done, with no cap on how many run at once.
UNLIMITED_TRANSLATION_CONCURRENCY = 0


def load_config() -> dict[str, Any]:
    config = read_json(settings.CONFIG_PATH, {})
    if not isinstance(config, dict):
        raise AppError("translator_config.json must contain a JSON object.", 500)
    old_model = str(config.get("model", "")).strip()
    openrouter_api_key = str(config.get("openrouter_api_key", config.get("api_key", "")))
    translation_model = str(
        config.get("translation_model", old_model or settings.DEFAULT_TRANSLATION_MODEL)
    ).strip()
    glossary_model = str(config.get("glossary_model", settings.DEFAULT_GLOSSARY_MODEL)).strip()
    translation_model = translation_model or settings.DEFAULT_TRANSLATION_MODEL
    glossary_model = glossary_model or settings.DEFAULT_GLOSSARY_MODEL
    translation_provider = provider_for_config(
        config, "translation_provider", settings.DEFAULT_TRANSLATION_PROVIDER
    )
    glossary_provider = provider_for_config(
        config, "glossary_provider", settings.DEFAULT_GLOSSARY_PROVIDER
    )
    translation_model, translation_provider = normalize_preset_model(
        translation_model, translation_provider
    )
    glossary_model, glossary_provider = normalize_preset_model(glossary_model, glossary_provider)
    added_models = normalize_models(config.get("added_models", config.get("favorite_models", [])))
    translation_model, translation_provider = added_selection(
        translation_model, translation_provider, added_models
    )
    glossary_model, glossary_provider = added_selection(
        glossary_model, glossary_provider, added_models
    )
    return {
        "openrouter_api_key": openrouter_api_key,
        "translation_backend": backend_for_config(config, "translation_backend"),
        "glossary_backend": backend_for_config(config, "glossary_backend"),
        "translation_reasoning_effort": reasoning_effort_for_config(
            config, "translation_reasoning_effort"
        ),
        "glossary_reasoning_effort": reasoning_effort_for_config(
            config, "glossary_reasoning_effort"
        ),
        "translation_service_tier": service_tier_for_config(config, "translation_service_tier"),
        "glossary_service_tier": service_tier_for_config(config, "glossary_service_tier"),
        "codex_fast_mode": config.get("codex_fast_mode") is True,
        "codex_wait_for_limit_reset": config.get("codex_wait_for_limit_reset") is not False,
        "codex_translation_model": str(config.get("codex_translation_model", "")).strip(),
        "codex_glossary_model": str(config.get("codex_glossary_model", "")).strip(),
        "translation_model": translation_model,
        "translation_provider": translation_provider,
        "glossary_model": glossary_model,
        "glossary_provider": glossary_provider,
        "glossary_strategy": glossary_strategy_for_config(config),
        "translation_concurrency": translation_concurrency_for_config(config),
        "added_models": added_models,
    }


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    keep_openrouter_key = (
        config.get("keep_existing_openrouter_key")
        or ("openrouter_api_key" not in config and "api_key" not in config)
    )
    openrouter_api_key = str(
        current["openrouter_api_key"]
        if keep_openrouter_key
        else config.get("openrouter_api_key", config.get("api_key", ""))
    ).strip()
    translation_model = str(
        config.get("translation_model", current["translation_model"])
        or current["translation_model"]
    ).strip()
    translation_provider = selected_provider(
        config, "translation_provider", translation_model, current["translation_provider"]
    )
    glossary_model = str(
        config.get("glossary_model", current["glossary_model"])
        or current["glossary_model"]
    ).strip()
    glossary_provider = selected_provider(
        config, "glossary_provider", glossary_model, current["glossary_provider"]
    )
    translation_model, translation_provider = normalize_preset_model(
        translation_model, translation_provider
    )
    glossary_model, glossary_provider = normalize_preset_model(glossary_model, glossary_provider)
    added_models = normalize_models(
        config.get("added_models", config.get("favorite_models", current["added_models"]))
    )
    # Removing a model from the list also deselects it.
    translation_model, translation_provider = added_selection(
        translation_model, translation_provider, added_models
    )
    glossary_model, glossary_provider = added_selection(
        glossary_model, glossary_provider, added_models
    )
    if bool(translation_model) != bool(translation_provider) or bool(glossary_model) != bool(
        glossary_provider
    ):
        raise AppError("Model and provider must be configured together.")
    translation_backend = selected_backend(config, "translation_backend", current)
    glossary_backend = selected_backend(config, "glossary_backend", current)
    translation_reasoning_effort = selected_reasoning_effort(
        config, "translation_reasoning_effort", current
    )
    glossary_reasoning_effort = selected_reasoning_effort(
        config, "glossary_reasoning_effort", current
    )
    translation_service_tier = selected_service_tier(config, "translation_service_tier", current)
    glossary_service_tier = selected_service_tier(config, "glossary_service_tier", current)
    codex_fast_mode = config.get("codex_fast_mode", current["codex_fast_mode"])
    if not isinstance(codex_fast_mode, bool):
        raise AppError("codex_fast_mode must be true or false.")
    codex_wait_for_limit_reset = config.get(
        "codex_wait_for_limit_reset", current["codex_wait_for_limit_reset"]
    )
    if not isinstance(codex_wait_for_limit_reset, bool):
        raise AppError("codex_wait_for_limit_reset must be true or false.")
    glossary_strategy = selected_glossary_strategy(config, current)
    translation_concurrency = selected_translation_concurrency(config, current)
    codex_translation_model = str(
        config.get("codex_translation_model", current["codex_translation_model"])
    ).strip()
    codex_glossary_model = str(
        config.get("codex_glossary_model", current["codex_glossary_model"])
    ).strip()
    if translation_backend == "codex" and not codex_translation_model:
        raise AppError("Select a Codex translation model.")
    if glossary_backend == "codex" and not codex_glossary_model:
        raise AppError("Select a Codex glossary model.")
    saved = {
        "openrouter_api_key": openrouter_api_key,
        "translation_backend": translation_backend,
        "glossary_backend": glossary_backend,
        "translation_reasoning_effort": translation_reasoning_effort,
        "glossary_reasoning_effort": glossary_reasoning_effort,
        "translation_service_tier": translation_service_tier,
        "glossary_service_tier": glossary_service_tier,
        "codex_fast_mode": codex_fast_mode,
        "codex_wait_for_limit_reset": codex_wait_for_limit_reset,
        "codex_translation_model": codex_translation_model,
        "codex_glossary_model": codex_glossary_model,
        "translation_model": translation_model,
        "translation_provider": translation_provider,
        "glossary_model": glossary_model,
        "glossary_provider": glossary_provider,
        "glossary_strategy": glossary_strategy,
        "translation_concurrency": translation_concurrency,
        "added_models": added_models,
    }
    write_json(settings.CONFIG_PATH, saved)
    return saved


def public_config() -> dict[str, Any]:
    config = load_config()
    return {
        "has_openrouter_api_key": bool(config["openrouter_api_key"]),
        "openrouter_api_key_mask": mask_key(config["openrouter_api_key"]),
        "translation_backend": config["translation_backend"],
        "glossary_backend": config["glossary_backend"],
        "translation_reasoning_effort": config["translation_reasoning_effort"],
        "glossary_reasoning_effort": config["glossary_reasoning_effort"],
        "translation_service_tier": config["translation_service_tier"],
        "glossary_service_tier": config["glossary_service_tier"],
        "codex_fast_mode": config["codex_fast_mode"],
        "codex_wait_for_limit_reset": config["codex_wait_for_limit_reset"],
        "codex_translation_model": config["codex_translation_model"],
        "codex_glossary_model": config["codex_glossary_model"],
        "translation_model": config["translation_model"],
        "translation_provider": config["translation_provider"],
        "glossary_model": config["glossary_model"],
        "glossary_provider": config["glossary_provider"],
        "glossary_strategy": config["glossary_strategy"],
        "translation_concurrency": config["translation_concurrency"],
        "added_models": config["added_models"],
    }


def mask_key(api_key: str) -> str:
    if not api_key:
        return ""
    if len(api_key) <= 8:
        return "********"
    return f"{api_key[:4]}...{api_key[-4:]}"


def backend_for_config(config: dict[str, Any], key: str) -> str:
    backend = str(config.get(key, "openrouter")).strip() or "openrouter"
    return backend if backend in ALLOWED_BACKENDS else "openrouter"


def selected_backend(config: dict[str, Any], key: str, current: dict[str, Any]) -> str:
    backend = str(config.get(key, current[key])).strip() or current[key]
    if backend not in ALLOWED_BACKENDS:
        raise AppError(f"{key} must be 'openrouter' or 'codex'.")
    return backend


def reasoning_effort_for_config(config: dict[str, Any], key: str) -> str:
    effort = str(config.get(key, "none")).strip() or "none"
    return effort if effort in ALLOWED_REASONING_EFFORTS else "none"


def selected_reasoning_effort(
    config: dict[str, Any], key: str, current: dict[str, Any]
) -> str:
    effort = str(config.get(key, current[key])).strip() or current[key]
    if effort not in ALLOWED_REASONING_EFFORTS:
        raise AppError(f"{key} must be 'none', 'low', 'medium', or 'high'.")
    return effort


def service_tier_for_config(config: dict[str, Any], key: str) -> str:
    tier = str(config.get(key, "default")).strip() or "default"
    return tier if tier in ALLOWED_SERVICE_TIERS else "default"


def selected_service_tier(config: dict[str, Any], key: str, current: dict[str, Any]) -> str:
    tier = str(config.get(key, current[key])).strip() or current[key]
    if tier not in ALLOWED_SERVICE_TIERS:
        raise AppError(f"{key} must be 'default', 'flex', or 'priority'.")
    return tier


def glossary_strategy_for_config(config: dict[str, Any]) -> str:
    strategy = str(config.get("glossary_strategy", "full")).strip() or "full"
    return strategy if strategy in ALLOWED_GLOSSARY_STRATEGIES else "full"


def selected_glossary_strategy(config: dict[str, Any], current: dict[str, Any]) -> str:
    strategy = str(config.get("glossary_strategy", current["glossary_strategy"])).strip()
    strategy = strategy or current["glossary_strategy"]
    if strategy not in ALLOWED_GLOSSARY_STRATEGIES:
        raise AppError("glossary_strategy must be 'full' or 'rolling'.")
    return strategy


def translation_concurrency_for_config(config: dict[str, Any]) -> int:
    value = config.get("translation_concurrency", DEFAULT_TRANSLATION_CONCURRENCY)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_TRANSLATION_CONCURRENCY
    if value == UNLIMITED_TRANSLATION_CONCURRENCY:
        return value
    return min(max(value, 1), MAX_TRANSLATION_CONCURRENCY)


def translation_concurrency_limit(config: dict[str, Any]) -> float:
    """The configured concurrency as a number to compare against; no limit is infinite."""
    value = translation_concurrency_for_config(config)
    return math.inf if value == UNLIMITED_TRANSLATION_CONCURRENCY else value


def selected_translation_concurrency(config: dict[str, Any], current: dict[str, Any]) -> int:
    value = config.get("translation_concurrency", current["translation_concurrency"])
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not (
            value == UNLIMITED_TRANSLATION_CONCURRENCY
            or 1 <= value <= MAX_TRANSLATION_CONCURRENCY
        )
    ):
        raise AppError(
            f"translation_concurrency must be a whole number from 1 to {MAX_TRANSLATION_CONCURRENCY}, "
            "or 0 for no limit."
        )
    return value


def safe_file_stem(value: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", value).strip(" .")
    if not stem:
        raise AppError("Invalid novel.")
    return stem


def provider_for_config(config: dict[str, Any], key: str, default_provider: str) -> str:
    provider = str(config.get(key, "")).strip()
    return provider or default_provider


def selected_provider(config: dict[str, Any], key: str, model: str, current_provider: str) -> str:
    if key not in config:
        return current_provider
    return str(config.get(key, "")).strip()


def normalize_models(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    models = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        model = str(item.get("model", "")).strip()
        provider = str(item.get("provider", "")).strip()
        key = (model, provider)
        if not model or not provider or key in seen:
            continue
        seen.add(key)
        models.append({"model": model, "provider": provider})
    return models


def added_selection(
    model: str, provider: str, added_models: list[dict[str, str]]
) -> tuple[str, str]:
    """An OpenRouter model is only selected while it is in the added models list."""
    if {"model": model, "provider": provider} in added_models:
        return model, provider
    return "", ""


def normalize_preset_model(model: str, provider: str) -> tuple[str, str]:
    suffix_matches = [
        preset
        for preset in settings.LEGACY_MODEL_PRESETS
        if model == preset["model"].rsplit("/", 1)[-1]
    ]
    if len(suffix_matches) == 1:
        preset = suffix_matches[0]
        return preset["model"], preset["provider"]
    for preset in settings.LEGACY_MODEL_PRESETS:
        preset_model = preset["model"]
        preset_provider = preset["provider"]
        if model == preset_model:
            return model, provider or preset_provider
    return model, provider
