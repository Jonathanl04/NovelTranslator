from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from novel_translator import cost_estimate, openrouter, usage

NOON = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BREAKPOINT = {"mode": "explicit"}
# OpenRouter's listing for a GPT-6.1 model: long-prompt rates from 272K tokens.
TERRA_PRICING = {
    "prompt": "0.000001",
    "completion": "0.000005",
    "input_cache_read": "0.00000005",
    "input_cache_write": "0.00000125",
    "overrides": [
        {
            "min_prompt_tokens": 272000,
            "prompt": "0.000002",
            "completion": "0.0000075",
            "input_cache_read": "0.0000001",
            "input_cache_write": "0.0000025",
        }
    ],
}


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return b'{"usage": {"prompt_tokens": 1}}'


def lines(count: int, start: int = 0) -> str:
    return "".join(f"line {index}\n" for index in range(start, start + count))


class ExplicitCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payloads: list[dict] = []
        styles = {"openai/gpt-6.1-terra": "openai", "anthropic/claude-haiku-5.5": "anthropic"}
        for patcher in (
            patch.object(openrouter, "CACHE_CHUNK_LINES", 2),
            patch.object(openrouter, "cache_style", lambda model, provider="": styles.get(model, "")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def send(self, model: str, system: str, cache_prefix: str | None) -> dict:
        def opener(request, timeout):
            self.payloads.append(json.loads(request.data.decode("utf-8")))
            return FakeResponse()

        openrouter.call_openrouter(
            "key",
            model,
            [{"role": "system", "content": system}, {"role": "user", "content": "chapter"}],
            opener,
            cache_key="novel",
            cache_prefix=cache_prefix,
        )
        return self.payloads[-1]

    def blocks(self, payload: dict) -> list[tuple[str, bool]]:
        return [
            (block["text"], "prompt_cache_breakpoint" in block or "cache_control" in block)
            for block in payload["messages"][0]["content"]
        ]

    def test_openai_marks_every_chunk_and_leaves_the_chapter_unmarked(self) -> None:
        system = lines(5) + "recent"
        payload = self.send("openai/gpt-6.1-terra", system, lines(5))
        self.assertEqual(payload["prompt_cache_options"], {"mode": "explicit"})
        self.assertEqual(payload["prompt_cache_key"], "novel")
        self.assertEqual(
            self.blocks(payload),
            [(lines(2), True), (lines(2, 2), True), (lines(1, 4), True), ("recent", False)],
        )
        self.assertEqual(
            payload["messages"][0]["content"][0]["prompt_cache_breakpoint"], {"mode": "explicit"}
        )
        self.assertEqual(payload["messages"][1], {"role": "user", "content": "chapter"})

    def test_chunks_fall_in_the_same_places_as_the_prefix_grows(self) -> None:
        before = self.send("openai/gpt-6.1-terra", lines(5), lines(5))
        after = self.send("openai/gpt-6.1-terra", lines(8), lines(8))
        self.assertEqual(self.blocks(before)[:2], self.blocks(after)[:2])
        self.assertEqual([text for text, _ in self.blocks(after)], [lines(2), lines(2, 2), lines(2, 4), lines(2, 6)])

    def test_claude_marks_the_last_two_full_chunks_and_the_end(self) -> None:
        payload = self.send("anthropic/claude-haiku-5.5", lines(9), lines(9))
        self.assertNotIn("prompt_cache_options", payload)
        self.assertEqual([marked for _, marked in self.blocks(payload)], [False, False, True, True, True])
        self.assertEqual(payload["messages"][0]["content"][-1]["cache_control"], {"type": "ephemeral"})

    def test_empty_prefix_turns_caching_off(self) -> None:
        payload = self.send("openai/gpt-6.1-terra", "rules", "")
        self.assertEqual(payload["prompt_cache_options"], {"mode": "explicit"})
        self.assertEqual(payload["messages"][0], {"role": "system", "content": "rules"})
        claude = self.send("anthropic/claude-haiku-5.5", "rules", "")
        self.assertNotIn("prompt_cache_options", claude)
        self.assertEqual(claude["messages"][0], {"role": "system", "content": "rules"})

    def test_other_models_and_no_prefix_are_left_alone(self) -> None:
        for model, prefix in (
            ("openai/gpt-5-mini", "rules"),
            ("deepseek/v4", "rules"),
            ("google/gemini-2.5-flash-lite", "rules"),
            ("openai/gpt-6.1-terra", None),
        ):
            payload = self.send(model, "rules", prefix)
            self.assertNotIn("prompt_cache_options", payload)
            self.assertNotIn("prompt_cache_key", payload)
            self.assertEqual(payload["messages"][0], {"role": "system", "content": "rules"})


def endpoint(tag: str, write: str | None = "0.00000125", implicit: bool = False) -> dict:
    pricing = {"prompt": "0.000001"}
    if write is not None:
        pricing["input_cache_write"] = write
    return {"tag": tag, "supports_implicit_caching": implicit, "pricing": pricing}


class CacheStyleTests(unittest.TestCase):
    def style(self, tokenizer: str, endpoints: list[dict], provider: str = "") -> str:
        info = {"tokenizer": tokenizer, "endpoints": endpoints}
        with patch.object(openrouter, "model_cache_info", return_value=info):
            return openrouter.cache_style("some/model", provider)

    def test_marks_tested_families_whose_providers_bill_cache_writes(self) -> None:
        self.assertEqual(self.style("GPT", [endpoint("openai"), endpoint("openai/flex"), endpoint("azure")]), "openai")
        self.assertEqual(self.style("Claude", [endpoint("anthropic"), endpoint("amazon-bedrock")]), "anthropic")
        # Untested families, even when they bill writes.
        self.assertEqual(self.style("Gemini", [endpoint("google-ai-studio")]), "")
        self.assertEqual(self.style("Qwen", [endpoint("alibaba")]), "")

    def test_leaves_free_or_implicit_caching_alone(self) -> None:
        self.assertEqual(self.style("GPT", [endpoint("azure", write=None, implicit=True)]), "")
        self.assertEqual(self.style("GPT", [endpoint("openai", write="0")]), "")
        self.assertEqual(self.style("GPT", []), "")

    def test_checks_only_the_pinned_provider_or_else_every_endpoint(self) -> None:
        mixed = [endpoint("openai"), endpoint("openai/flex"), endpoint("cheap", write=None, implicit=True)]
        self.assertEqual(self.style("GPT", mixed, "openai"), "openai")
        self.assertEqual(self.style("GPT", mixed, "cheap"), "")
        self.assertEqual(self.style("GPT", mixed), "")
        self.assertEqual(self.style("GPT", mixed, "missing"), "")

    def test_missing_data_leaves_caching_alone(self) -> None:
        with patch.object(openrouter, "model_cache_info", return_value=None):
            self.assertEqual(openrouter.cache_style("openai/gpt-6.1-terra", "openai"), "")


class LongPromptPricingTests(unittest.TestCase):
    def mix(self, glossary_prompt: int, translation_prompt: int) -> dict:
        entries = [
            {"event": "glossary_done", "model": "m", "prompt_tokens": glossary_prompt, "cached_tokens": 0, "completion_tokens": 100},
            {"event": "translation_done", "model": "m", "prompt_tokens": translation_prompt, "cached_tokens": 0, "completion_tokens": 1000},
        ]
        return cost_estimate.token_mix(entries)

    def test_long_prompt_rates_apply_only_to_steps_that_reach_them(self) -> None:
        cost = cost_estimate.chapter_cost(self.mix(10000, 3000), TERRA_PRICING, NOON)
        # Write status unknown: uncached input costs the write rate, 1.25e-6.
        self.assertAlmostEqual(cost, 13000 * 1.25e-6 + 1100 * 5e-6)

        long_glossary = cost_estimate.chapter_cost(self.mix(300000, 3000), TERRA_PRICING, NOON)
        self.assertAlmostEqual(long_glossary, 300000 * 2.5e-6 + 100 * 7.5e-6 + 3000 * 1.25e-6 + 1000 * 5e-6)

    def test_usual_price_and_note_leave_out_long_prompt_rates(self) -> None:
        self.assertEqual(cost_estimate.current_prices(TERRA_PRICING, NOON)["prompt"], 1e-6)
        self.assertEqual(cost_estimate.current_prices(TERRA_PRICING, NOON, 272000)["prompt"], 2e-6)
        self.assertIsNone(cost_estimate.cost_range(self.mix(10000, 3000), TERRA_PRICING, NOON))
        self.assertEqual(cost_estimate.price_note(TERRA_PRICING), "1.5× prompts ≥272K")

    def test_reported_cache_writes_are_priced_exactly(self) -> None:
        entries = [
            {"event": "glossary_done", "model": "m", "prompt_tokens": 10000, "cached_tokens": 8000, "cache_write_tokens": 500, "completion_tokens": 0},
            {"event": "translation_done", "model": "m", "prompt_tokens": 3000, "cached_tokens": 0, "cache_write_tokens": 0, "completion_tokens": 0},
        ]
        cost = cost_estimate.chapter_cost(cost_estimate.token_mix(entries), TERRA_PRICING, NOON)
        self.assertAlmostEqual(cost, 8000 * 5e-8 + 500 * 1.25e-6 + 1500 * 1e-6 + 3000 * 1e-6)


class CacheWriteUsageTests(unittest.TestCase):
    def setUp(self) -> None:
        usage.reset_usage()
        self.addCleanup(usage.reset_usage)

    def test_counts_cache_writes_apart_from_misses(self) -> None:
        usage.record_llm_usage(
            "openrouter:openai/gpt-6.1-terra",
            {"usage": {"prompt_tokens": 1000, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 300}}},
        )
        bucket = usage.current_usage()["by_model"]["openrouter:openai/gpt-6.1-terra"]
        self.assertEqual(bucket["prompt_cache_hit_tokens"], 600)
        self.assertEqual(bucket["prompt_cache_write_tokens"], 300)
        self.assertEqual(bucket["prompt_cache_miss_tokens"], 100)

    def test_codex_estimate_prices_unreported_writes_at_the_write_rate(self) -> None:
        bucket = {
            "prompt_cache_hit_tokens": 1_000_000,
            "prompt_cache_miss_tokens": 1_000_000,
            "prompt_cache_write_tokens": 0,
            "completion_tokens": 1_000_000,
            "total_tokens": 3_000_000,
        }
        with patch.object(openrouter, "openrouter_pricing_catalog", return_value={"openai/gpt-6.1-terra": TERRA_PRICING}):
            estimates = openrouter.codex_api_cost_estimates({"codex:gpt-6.1-terra": bucket})
        self.assertAlmostEqual(estimates["gpt-6.1-terra"], 0.05 + 1.25 + 5)


if __name__ == "__main__":
    unittest.main()
