import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import settings
from .cost_estimate import provider_costs
from .errors import AppError
from .failure_log import log_request_error
from .usage import record_llm_usage


OPENROUTER_TIMEOUT_SECONDS = 300
# Flex runs at lower priority; OpenAI recommends allowing up to 15 minutes.
OPENROUTER_FLEX_TIMEOUT_SECONDS = 900
SERVICE_TIERS = {"default", "flex", "priority"}
# The tiers a provider can offer on top of default, in display order.
OPT_IN_SERVICE_TIERS = ("flex", "priority")
OPENROUTER_TIMEOUT_MESSAGE = "OpenRouter request timed out."
_json_object_unsupported: set[tuple[str, str]] = set()
_json_schema_unsupported: set[tuple[str, str]] = set()
_response_format_lock = threading.Lock()
_pricing_lock = threading.Lock()
_pricing_catalog: dict[str, dict[str, Any]] = {}
_pricing_expires_at = 0.0


def openrouter_pricing_catalog() -> dict[str, dict[str, Any]]:
    global _pricing_catalog, _pricing_expires_at
    with _pricing_lock:
        if time.monotonic() < _pricing_expires_at:
            return _pricing_catalog
        try:
            with urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=5) as response:
                payload = json.load(response)
            models = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(models, list):
                raise ValueError("Missing model list.")
        except (OSError, ValueError):
            _pricing_catalog = {}
            _pricing_expires_at = time.monotonic() + 60
            return _pricing_catalog

        _pricing_catalog = {}
        for model in models:
            if not isinstance(model, dict) or not isinstance(model.get("pricing"), dict):
                continue
            slug = model.get("id")
            if not isinstance(slug, str) or not slug.startswith("openai/") or ":" in slug:
                continue
            _pricing_catalog[slug] = model["pricing"]
            canonical_slug = model.get("canonical_slug")
            if isinstance(canonical_slug, str) and canonical_slug.startswith("openai/"):
                _pricing_catalog.setdefault(canonical_slug, model["pricing"])
        _pricing_expires_at = time.monotonic() + 3600
        return _pricing_catalog


def codex_api_cost_estimates(by_model: dict[str, Any]) -> dict[str, float | None]:
    codex_usage = {
        model.removeprefix("codex:"): bucket
        for model, bucket in by_model.items()
        if model.startswith("codex:") and bucket["total_tokens"]
    }
    if not codex_usage:
        return {}

    catalog = openrouter_pricing_catalog()
    estimates: dict[str, float | None] = {}
    for model, bucket in codex_usage.items():
        prices = catalog.get(f"openai/{model}", {})
        amounts = (
            ("prompt", bucket["prompt_cache_miss_tokens"]),
            ("input_cache_read", bucket["prompt_cache_hit_tokens"]),
            ("completion", bucket["completion_tokens"]),
        )
        try:
            charges = [(float(prices[key]), tokens) for key, tokens in amounts if tokens]
            estimates[model] = (
                sum(rate * tokens for rate, tokens in charges)
                if all(math.isfinite(rate) and rate >= 0 for rate, _ in charges)
                else None
            )
        except (KeyError, TypeError, ValueError):
            estimates[model] = None
    return estimates


def call_openrouter(
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    provider: str = "",
    opener: Any = urllib.request.urlopen,
    output_schema: dict[str, Any] | None = None,
    reasoning_effort: str = "none",
    service_tier: str = "default",
) -> dict[str, Any]:
    if callable(provider):
        opener = provider
        provider = ""
    if reasoning_effort not in {"none", "low", "medium", "high"}:
        raise AppError("Reasoning effort must be 'none', 'low', 'medium', or 'high'.")
    if service_tier not in SERVICE_TIERS:
        raise AppError("Service tier must be 'default', 'flex', or 'priority'.")
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 1,
        "stream": False,
        "reasoning": {"effort": reasoning_effort, "exclude": True},
    }
    if service_tier != "default":
        payload["service_tier"] = service_tier
    if reasoning_effort == "none":
        payload["thinking"] = {"type": "disabled"}
    if output_schema is not None and json_schema_supported(model, provider):
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "novel_translator_response",
                "strict": False,
                "schema": output_schema,
            },
        }
    elif json_object_supported(model, provider):
        payload["response_format"] = {"type": "json_object"}
    if provider:
        payload["provider"] = {
            "only": [provider],
            "allow_fallbacks": False,
        }
    return post_openrouter(api_key, model, payload, opener)


def openrouter_log_model(usage_model: str, payload: dict[str, Any]) -> str:
    provider = provider_from_payload(payload)
    tier = payload.get("service_tier")
    return (
        f"openrouter:{usage_model}"
        + (f" via {provider}" if provider else "")
        + (f" ({tier})" if tier else "")
    )


def post_openrouter(api_key: str, usage_model: str, payload: dict[str, Any], opener: Any) -> dict[str, Any]:
    request = urllib.request.Request(
        settings.OPENROUTER_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    log_model = openrouter_log_model(usage_model, payload)
    timeout = (
        OPENROUTER_FLEX_TIMEOUT_SECONDS
        if payload.get("service_tier") == "flex"
        else OPENROUTER_TIMEOUT_SECONDS
    )
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except TimeoutError as exc:
        log_request_error("timeout", str(exc) or OPENROUTER_TIMEOUT_MESSAGE, log_model)
        raise AppError(OPENROUTER_TIMEOUT_MESSAGE, 502) from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        response_format = unavailable_response_format(payload, detail)
        if response_format == "json_schema":
            payload_provider = provider_from_payload(payload)
            remember_json_schema_unsupported(usage_model, payload_provider)
            retry_payload = dict(payload)
            if json_object_supported(usage_model, payload_provider):
                retry_payload["response_format"] = {"type": "json_object"}
            else:
                retry_payload.pop("response_format", None)
            return post_openrouter(api_key, usage_model, retry_payload, opener)
        if response_format == "json_object":
            remember_json_object_unsupported(usage_model, provider_from_payload(payload))
            retry_payload = dict(payload)
            retry_payload.pop("response_format", None)
            return post_openrouter(api_key, usage_model, retry_payload, opener)
        log_request_error("http_error", f"HTTP {exc.code}", log_model, raw_response=detail)
        raise AppError(f"OpenRouter request failed: HTTP {exc.code} {detail}", 502) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            log_request_error("timeout", str(exc.reason) or OPENROUTER_TIMEOUT_MESSAGE, log_model)
            raise AppError(OPENROUTER_TIMEOUT_MESSAGE, 502) from exc
        log_request_error("url_error", str(exc.reason), log_model)
        raise AppError(f"OpenRouter request failed: {exc.reason}", 502) from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        log_request_error("invalid_api_json", str(exc), log_model, raw_response=raw)
        raise AppError("OpenRouter returned invalid API JSON.", 502) from exc

    if isinstance(data, dict):
        record_llm_usage(usage_model, data)
    return data


def unavailable_response_format(payload: dict[str, Any], detail: str) -> str | None:
    response_format = payload.get("response_format")
    if not isinstance(response_format, dict):
        return None
    format_type = response_format.get("type")
    if format_type not in {"json_schema", "json_object"}:
        return None
    detail_lower = detail.lower()
    format_mentioned = (
        format_type in detail_lower
        or "structured output" in detail_lower
        or "response_format" in detail_lower
        or "response format" in detail_lower
    )
    unavailable = (
        "not support" in detail_lower
        or "unsupported" in detail_lower
        or "unavailable" in detail_lower
    )
    return str(format_type) if format_mentioned and unavailable else None


def json_object_supported(model: str, provider: str) -> bool:
    with _response_format_lock:
        return (model, provider) not in _json_object_unsupported


def json_schema_supported(model: str, provider: str) -> bool:
    with _response_format_lock:
        return (model, provider) not in _json_schema_unsupported


def remember_json_object_unsupported(model: str, provider: str) -> None:
    with _response_format_lock:
        _json_object_unsupported.add((model, provider))


def remember_json_schema_unsupported(model: str, provider: str) -> None:
    with _response_format_lock:
        _json_schema_unsupported.add((model, provider))


def provider_from_payload(payload: dict[str, Any]) -> str:
    provider = payload.get("provider")
    if not isinstance(provider, dict):
        return ""
    only = provider.get("only")
    if isinstance(only, list) and only:
        return str(only[0])
    return ""


def openrouter_model_providers(
    model: str,
    api_key: str = "",
    opener: Any = urllib.request.urlopen,
) -> list[dict[str, Any]]:
    return providers_from_endpoints(openrouter_model_endpoints(model, api_key, opener))


def openrouter_provider_costs(
    model: str,
    api_key: str = "",
    opener: Any = urllib.request.urlopen,
) -> dict[str, Any]:
    """The model's providers with prices and an estimated cost per chapter from past usage."""
    endpoints = openrouter_model_endpoints(model, api_key, opener)
    return provider_costs(model.strip(), endpoints, providers_from_endpoints(endpoints))


def openrouter_model_endpoints(
    model: str,
    api_key: str = "",
    opener: Any = urllib.request.urlopen,
) -> list[Any]:
    model = model.strip()
    if not model:
        raise AppError("model is required.")
    encoded_model = urllib.parse.quote(model, safe="/")
    request = urllib.request.Request(
        f"https://openrouter.ai/api/v1/models/{encoded_model}/endpoints",
        headers=openrouter_headers(api_key),
        method="GET",
    )
    try:
        with opener(request, timeout=30) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AppError(f"OpenRouter providers failed: HTTP {exc.code} {detail}", 502) from exc
    except urllib.error.URLError as exc:
        raise AppError(f"OpenRouter providers failed: {exc.reason}", 502) from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError("OpenRouter returned invalid provider JSON.", 502) from exc

    return endpoint_items(data)


def providers_from_endpoints(endpoints: list[Any]) -> list[dict[str, Any]]:
    """One entry per provider, with the opt-in service tiers it offers for the model.

    OpenRouter lists each opt-in tier as its own endpoint, tagged like
    "openai/flex" and marked with service_tier. Those are not providers to
    pin: a request pinned to "openai" with service_tier "flex" reaches them.
    """
    providers: list[dict[str, Any]] = []
    by_tag: dict[str, dict[str, Any]] = {}
    tier_endpoints: list[tuple[str, str]] = []
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        tag = str(endpoint.get("tag") or endpoint.get("provider") or "").strip()
        if not tag:
            continue
        tier = str(endpoint.get("service_tier") or "").strip()
        if tier and tier != "default":
            tier_endpoints.append((tag, tier))
            continue
        if tag in by_tag:
            continue
        name = str(endpoint.get("provider_name") or endpoint.get("name") or tag).strip()
        entry = {"provider": tag, "name": name or tag, "service_tiers": []}
        by_tag[tag] = entry
        providers.append(entry)
    for tag, tier in tier_endpoints:
        entry = by_tag.get(tag.rsplit("/", 1)[0])
        if entry is not None and tier in OPT_IN_SERVICE_TIERS and tier not in entry["service_tiers"]:
            entry["service_tiers"].append(tier)
    for entry in providers:
        entry["service_tiers"].sort(key=OPT_IN_SERVICE_TIERS.index)
    return providers


def openrouter_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def endpoint_items(data: Any) -> list[Any]:
    if isinstance(data, dict):
        nested = data.get("data")
        if isinstance(nested, dict) and isinstance(nested.get("endpoints"), list):
            return nested["endpoints"]
        if isinstance(nested, list):
            return nested
        if isinstance(data.get("endpoints"), list):
            return data["endpoints"]
    return []
