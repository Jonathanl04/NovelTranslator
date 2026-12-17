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
# How each model family marks what to cache, by OpenRouter's tokenizer name.
# Families left out cache on their own: Gemini caches implicitly for free and
# OpenRouter passes it only the last marker, so a growing glossary would pay
# to write the whole prefix again; Qwen gave inconsistent results in testing.
CACHE_STYLE_BY_TOKENIZER = {"GPT": "openai", "Claude": "anthropic"}
# How long a model's caching data from OpenRouter is reused, and how soon a
# failed lookup is tried again.
CACHE_INFO_TTL_SECONDS = 3600
CACHE_INFO_RETRY_SECONDS = 60
_cache_info: dict[str, tuple[float, dict[str, Any] | None]] = {}
_cache_info_lock = threading.Lock()
# Cached prompts are cut into chunks of this many lines; see apply_explicit_cache.
CACHE_CHUNK_LINES = 32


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
        written = bucket.get("prompt_cache_write_tokens", 0)
        misses = bucket["prompt_cache_miss_tokens"]
        if not prices.get("input_cache_write"):
            # No write price: writes cost the input rate.
            written, misses = 0, misses + written
        elif not written:
            # Codex caches automatically, which on these models writes every
            # uncached prompt token to the cache. When it does not report the
            # writes, count every miss as one.
            written, misses = misses, 0
        amounts = (
            ("prompt", misses),
            ("input_cache_write", written),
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
    cache_key: str = "",
    cache_prefix: str | None = None,
) -> dict[str, Any]:
    """Send one chat request.

    cache_prefix asks for explicit prompt caching on models that support it:
    the start of the system message to cache, or "" to cache nothing. None
    leaves caching to the provider.
    """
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
    if cache_prefix is not None:
        apply_explicit_cache(payload, cache_style(model, provider), cache_key, cache_prefix)
    return post_openrouter(api_key, model, payload, opener)


def model_cache_info(model: str) -> dict[str, Any] | None:
    """The model's tokenizer and endpoints from OpenRouter, or None when they
    cannot be loaded. Cached; see CACHE_INFO_TTL_SECONDS."""
    with _cache_info_lock:
        expires, info = _cache_info.get(model, (0.0, None))
        if time.monotonic() < expires:
            return info
    try:
        encoded = urllib.parse.quote(model, safe="/")
        with urllib.request.urlopen(f"https://openrouter.ai/api/v1/models/{encoded}/endpoints", timeout=10) as response:
            data = json.load(response).get("data")
        architecture = data.get("architecture") or {}
        info = {"tokenizer": architecture.get("tokenizer") or "", "endpoints": endpoint_items({"data": data})}
        ttl = CACHE_INFO_TTL_SECONDS
    except (OSError, ValueError, AttributeError):
        info, ttl = None, CACHE_INFO_RETRY_SECONDS
    with _cache_info_lock:
        _cache_info[model] = (time.monotonic() + ttl, info)
    return info


def cache_style(model: str, provider: str = "") -> str:
    """How to mark a request's cached prefix: "openai" (explicit mode with
    prompt_cache_breakpoint), "anthropic" (cache_control markers), or "" to
    leave caching to the provider.

    From OpenRouter's data: markers are used only when every endpoint the
    request can reach (the pinned provider's, or all) bills cache writes and
    none caches implicitly, and the model family is one that has been tested.
    """
    info = model_cache_info(model.strip())
    if not info:
        return ""
    endpoints = [
        endpoint
        for endpoint in info["endpoints"]
        if isinstance(endpoint, dict)
        and (not provider or endpoint.get("tag") == provider or str(endpoint.get("tag", "")).startswith(f"{provider}/"))
    ]
    bills_writes = endpoints and all(
        not endpoint.get("supports_implicit_caching")
        and (price_value((endpoint.get("pricing") or {}).get("input_cache_write")) or 0) > 0
        for endpoint in endpoints
    )
    return CACHE_STYLE_BY_TOKENIZER.get(info["tokenizer"], "") if bills_writes else ""


def price_value(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def apply_explicit_cache(
    payload: dict[str, Any], style: str, cache_key: str, cache_prefix: str
) -> None:
    """Mark the system message's cache_prefix for caching.

    Only the marked prefix is written, so the chapter text after it is not.
    A request finds a cache entry only at a breakpoint of its own, and the
    glossary grows at its end between chapters, so the prefix is cut into
    chunks of CACHE_CHUNK_LINES lines. The cuts fall in the same places in
    every request (OpenAI only matches a prefix sent in the same pieces), and
    chunk ends carry breakpoints, so the next request reads the last chunk end
    it shares with this one and writes only the rest. OpenAI marks every chunk:
    in testing it missed a shared chunk end when only the last few were marked.
    Claude allows four breakpoints and finds the last two full chunk ends.
    """
    if not style:
        return
    if style == "openai":
        # Explicit mode: nothing unmarked is written, so "" caches nothing.
        payload["prompt_cache_options"] = {"mode": "explicit"}
        if cache_key:
            payload["prompt_cache_key"] = cache_key
    messages = payload["messages"]
    if not cache_prefix or not messages or messages[0].get("role") != "system":
        return
    system = messages[0].get("content")
    if not isinstance(system, str) or not system.startswith(cache_prefix):
        return
    lines = cache_prefix.splitlines(keepends=True)
    chunks = ["".join(lines[start:start + CACHE_CHUNK_LINES]) for start in range(0, len(lines), CACHE_CHUNK_LINES)]
    full = len(lines) // CACHE_CHUNK_LINES
    if style == "openai":
        marked = set(range(len(chunks)))
    else:
        marked = {full - 2, full - 1, len(chunks) - 1}
    marker = (
        {"prompt_cache_breakpoint": {"mode": "explicit"}}
        if style == "openai"
        else {"cache_control": {"type": "ephemeral"}}
    )
    blocks = [
        {"type": "text", "text": chunk, **(marker if index in marked else {})}
        for index, chunk in enumerate(chunks)
    ]
    if len(cache_prefix) < len(system):
        blocks.append({"type": "text", "text": system[len(cache_prefix):]})
    payload["messages"] = [{**messages[0], "content": blocks}, *messages[1:]]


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
