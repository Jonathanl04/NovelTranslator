"""Estimate what a chapter would cost on each OpenRouter provider of a model.

The token mix comes from the activity log: how many uncached prompt, cached
prompt and completion tokens a chapter's glossary step and translation took.
When this model, or this exact provider, has history of its own, that history
is used; otherwise the estimate falls back to every model's history, which
ranks providers correctly but can be off in absolute terms because tokenizers
differ.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import settings
from .activity_log import ACTIVITY_LOG_BACKUPS
from .jsonl_log import rotated_path

# The most recent chapters an estimate looks at, so old prompts do not dominate.
HISTORY_CHAPTERS = 300
# A provider needs this many chapters of its own before its actuals replace the shared mix.
PROVIDER_HISTORY_MIN_CHAPTERS = 5
DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_SHORT = {"monday": "Mon", "tuesday": "Tue", "wednesday": "Wed", "thursday": "Thu", "friday": "Fri", "saturday": "Sat", "sunday": "Sun"}
WORKLOAD_EVENTS = {"glossary_done": "glossary", "translation_done": "translation"}


def provider_costs(
    model: str,
    endpoints: list[Any],
    providers: list[dict[str, Any]],
    log_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The providers list, each entry with its quantization, current prices and
    estimated cost per chapter, plus a description of the history used."""
    now = now or datetime.now(timezone.utc)
    entries = read_history(log_path or settings.ACTIVITY_LOG)
    model_prefix = f"openrouter:{model}"
    model_entries = [entry for entry in entries if label_model(entry["model"]) == model_prefix]
    if count_chapters(model_entries):
        basis_entries, source = model_entries, "model"
    else:
        basis_entries, source = entries, "all"
    basis = token_mix(basis_entries)

    by_tag: dict[str, dict[str, Any]] = {}
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        tag = str(endpoint.get("tag") or endpoint.get("provider") or "").strip()
        tier = str(endpoint.get("service_tier") or "").strip()
        if tag and (not tier or tier == "default"):
            by_tag.setdefault(tag, endpoint)

    results = []
    for provider in providers:
        endpoint = by_tag.get(provider["provider"], {})
        pricing = endpoint.get("pricing") if isinstance(endpoint.get("pricing"), dict) else {}
        prices = current_prices(pricing, now)
        own = token_mix(
            [entry for entry in model_entries if label_provider(entry["model"]) == provider["provider"]]
        )
        mix = own if own["chapters"] >= PROVIDER_HISTORY_MIN_CHAPTERS else basis
        results.append(
            {
                **provider,
                "quantization": str(endpoint.get("quantization") or "unknown"),
                "spot": "spot" in provider["provider"].split("/"),
                "prices": prices,
                "price_note": price_note(pricing),
                "price_override_now": prices != current_prices({**pricing, "overrides": []}, now),
                "cost_per_chapter": chapter_cost(mix, prices),
                "cost_range": cost_range(mix, pricing, now),
                "estimate_source": "provider" if mix is own else source,
                "provider_chapters": own["chapters"],
                "provider_cache_hit_rate": own["cache_hit_rate"],
            }
        )
    results.sort(key=lambda item: (item["cost_per_chapter"] is None, item["cost_per_chapter"] or 0))
    return {
        "basis": {
            "source": source if basis["chapters"] else "none",
            "chapters": basis["chapters"],
            "models": sorted({entry["model"] for entry in basis_entries}) if basis["chapters"] else [],
            "per_chapter": basis["per_chapter"],
            "cache_hit_rate": basis["cache_hit_rate"],
        },
        "providers": results,
    }


def read_history(path: Path) -> list[dict[str, Any]]:
    """Glossary and translation entries with token counts, oldest first."""
    entries: list[dict[str, Any]] = []
    paths = [rotated_path(path, index) for index in range(ACTIVITY_LOG_BACKUPS, 0, -1)] + [path]
    for log in paths:
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(entry, dict)
                and entry.get("event") in WORKLOAD_EVENTS
                and isinstance(entry.get("model"), str)
                and isinstance(entry.get("prompt_tokens"), int)
            ):
                entries.append(entry)
    return entries


def label_model(label: str) -> str:
    """'openrouter:deepseek/x via stepfun/fp8' -> 'openrouter:deepseek/x'."""
    return label.split(" via ", 1)[0]


def label_provider(label: str) -> str:
    return label.split(" via ", 1)[1] if " via " in label else ""


def count_chapters(entries: list[dict[str, Any]]) -> int:
    return sum(1 for entry in entries if entry["event"] == "translation_done")


def token_mix(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Average tokens per chapter over the most recent HISTORY_CHAPTERS chapters.

    A chapter is one translation; glossary steps in the same window are spread
    across those chapters, since a chapter can skip or repeat its glossary step.
    """
    translations = [index for index, entry in enumerate(entries) if entry["event"] == "translation_done"]
    # Start just after the translation before the window, so the window's first
    # chapter keeps the glossary step logged ahead of it.
    if len(translations) > HISTORY_CHAPTERS:
        window = entries[translations[-HISTORY_CHAPTERS - 1] + 1:]
    else:
        window = entries
    chapters = count_chapters(window)
    per_chapter: dict[str, dict[str, float]] = {}
    hit_total = prompt_total = 0
    for workload in WORKLOAD_EVENTS.values():
        totals = {"uncached": 0, "cached": 0, "completion": 0}
        for entry in window:
            if WORKLOAD_EVENTS[entry["event"]] != workload:
                continue
            prompt = max(entry.get("prompt_tokens") or 0, 0)
            cached = min(max(entry.get("cached_tokens") or 0, 0), prompt)
            totals["uncached"] += prompt - cached
            totals["cached"] += cached
            totals["completion"] += max(entry.get("completion_tokens") or 0, 0)
            hit_total += cached
            prompt_total += prompt
        per_chapter[workload] = {key: value / chapters if chapters else 0.0 for key, value in totals.items()}
    return {
        "chapters": chapters,
        "per_chapter": per_chapter,
        "cache_hit_rate": hit_total / prompt_total if prompt_total else None,
    }


def chapter_cost(mix: dict[str, Any], prices: dict[str, float | None]) -> float | None:
    if not mix["chapters"] or prices["prompt"] is None or prices["completion"] is None:
        return None
    cache_read = prices["cache_read"] if prices["cache_read"] is not None else prices["prompt"]
    # Providers that bill cache writes charge them on the new part of the prompt,
    # so uncached tokens cost the higher of the two rates. This errs high.
    uncached = max(prices["prompt"], prices["cache_write"] or 0.0)
    return sum(
        tokens["uncached"] * uncached + tokens["cached"] * cache_read + tokens["completion"] * prices["completion"]
        for tokens in mix["per_chapter"].values()
    )


def cost_range(mix: dict[str, Any], pricing: dict[str, Any], now: datetime) -> list[float] | None:
    """[cheapest, dearest] cost per chapter across the usual price and every
    time-of-day override, or None when the price never changes."""
    schedules = [{**pricing, "overrides": []}] + [
        {**pricing, **item, "overrides": []}
        for item in pricing.get("overrides") or []
        if isinstance(item, dict)
    ]
    costs = [
        cost
        for schedule in schedules
        if (cost := chapter_cost(mix, current_prices(schedule, now))) is not None
    ]
    if not costs or math.isclose(min(costs), max(costs)):
        return None
    return [min(costs), max(costs)]


def current_prices(pricing: dict[str, Any], now: datetime) -> dict[str, float | None]:
    """Per-token prices in effect now, applying the first matching time-of-day override."""
    active = next(
        (item for item in pricing.get("overrides") or [] if isinstance(item, dict) and override_active(item, now)),
        {},
    )
    merged = {**pricing, **active}
    return {
        "prompt": price(merged.get("prompt")),
        "completion": price(merged.get("completion")),
        "cache_read": price(merged.get("input_cache_read")),
        "cache_write": price(merged.get("input_cache_write")),
    }


def price(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def override_active(override: dict[str, Any], now: datetime) -> bool:
    days = override.get("utc_days")
    if isinstance(days, list) and days and DAY_NAMES[now.weekday()] not in days:
        return False
    start, end = override.get("utc_start"), override.get("utc_end")
    if not isinstance(start, int) or not isinstance(end, int):
        return True
    clock = now.hour * 100 + now.minute
    if end <= start:  # Wraps past midnight; an end of 0 means midnight.
        return clock >= start or clock < end
    return start <= clock < end


def price_note(pricing: dict[str, Any]) -> str:
    """'2× Mon–Fri 01:00–04:00, 06:00–10:00 UTC' for overrides that change the price."""
    base = price(pricing.get("completion"))
    if not base:
        return ""
    groups: dict[tuple[str, str], list[str]] = {}
    for item in pricing.get("overrides") or []:
        if not isinstance(item, dict):
            continue
        override = price(item.get("completion"))
        if override is None or math.isclose(override, base):
            continue
        key = (f"{override / base:.2g}×", override_days(item))
        groups.setdefault(key, []).append(override_hours(item))
    return "; ".join(
        " ".join(part for part in (ratio, days, ", ".join(hour for hour in hours if hour)) if part)
        + (" UTC" if any(hours) else "")
        for (ratio, days), hours in groups.items()
    )


def override_days(override: dict[str, Any]) -> str:
    days = override.get("utc_days")
    if not isinstance(days, list) or not days:
        return ""
    names = [DAY_SHORT.get(day, str(day)) for day in days]
    if names == ["Mon", "Tue", "Wed", "Thu", "Fri"]:
        return "Mon–Fri"
    if names == ["Sat", "Sun"]:
        return "weekends"
    return "/".join(names)


def override_hours(override: dict[str, Any]) -> str:
    start, end = override.get("utc_start"), override.get("utc_end")
    if not isinstance(start, int) or not isinstance(end, int):
        return ""
    return f"{start // 100:02d}:{start % 100:02d}–{end // 100:02d}:{end % 100:02d}"
