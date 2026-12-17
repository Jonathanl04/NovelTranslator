from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from novel_translator import cost_estimate, openrouter

MODEL = "deepseek/flash"
# A Wednesday.
NOON = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
PEAK = datetime(2026, 12, 16, 2, 30, tzinfo=timezone.utc)


def chapter(model: str, glossary: tuple[int, int, int], translation: tuple[int, int, int]) -> list[dict]:
    def event(name: str, tokens: tuple[int, int, int]) -> dict:
        prompt, cached, completion = tokens
        return {"event": name, "model": model, "prompt_tokens": prompt, "cached_tokens": cached, "completion_tokens": completion}

    return [event("glossary_done", glossary), event("translation_done", translation)]


def write_log(path: Path, entries: list[dict]) -> None:
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries) + "not json\n", encoding="utf-8")


ENDPOINTS = [
    {"tag": "cheap/fp4", "provider_name": "Cheap", "quantization": "fp4", "pricing": {"prompt": "0.1", "completion": "1", "input_cache_read": "0.01"}},
    {"tag": "steady", "provider_name": "Steady", "quantization": "fp8", "pricing": {"prompt": "0.2", "completion": "2", "input_cache_read": "0.02"}},
    {"tag": "nocache/spot", "provider_name": "NoCache", "pricing": {"prompt": "0.2", "completion": "1"}},
    {
        "tag": "peaky",
        "provider_name": "Peaky",
        "quantization": "bf16",
        "pricing": {
            "prompt": "0.1",
            "completion": "1",
            "input_cache_read": "0.01",
            "overrides": [
                {"utc_days": ["saturday", "sunday"], "prompt": "0.1", "completion": "1", "input_cache_read": "0.01"},
                {"utc_start": 100, "utc_end": 400, "utc_days": ["monday", "tuesday", "wednesday", "thursday", "friday"], "prompt": "0.2", "completion": "2", "input_cache_read": "0.02"},
            ],
        },
    },
    {"tag": "unpriced", "provider_name": "Unpriced"},
]


class CostEstimateTests(unittest.TestCase):
    def estimate(self, entries: list[dict], now: datetime = NOON) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "activity.jsonl"
            write_log(log, entries)
            return cost_estimate.provider_costs(
                MODEL, ENDPOINTS, openrouter.providers_from_endpoints(ENDPOINTS), log, now
            )

    def test_prices_the_shared_mix_per_provider_cheapest_first(self) -> None:
        # Per chapter: glossary 100 prompt (60 cached) + 10 out; translation 200 prompt + 50 out.
        history = chapter("codex:gpt", (100, 60, 10), (200, 0, 50)) * 2
        result = self.estimate(history)

        self.assertEqual(result["basis"]["source"], "all")
        self.assertEqual(result["basis"]["chapters"], 2)
        self.assertEqual(result["basis"]["models"], ["codex:gpt"])
        self.assertAlmostEqual(result["basis"]["cache_hit_rate"], 60 / 300)
        costs = {item["provider"]: item for item in result["providers"]}
        # uncached 240, cached 60, completion 60.
        self.assertAlmostEqual(costs["cheap/fp4"]["cost_per_chapter"], 240 * 0.1 + 60 * 0.01 + 60 * 1)
        self.assertAlmostEqual(costs["steady"]["cost_per_chapter"], 240 * 0.2 + 60 * 0.02 + 60 * 2)
        # No cache price: cached tokens cost the prompt price.
        self.assertAlmostEqual(costs["nocache/spot"]["cost_per_chapter"], 300 * 0.2 + 60 * 1)
        self.assertIsNone(costs["unpriced"]["cost_per_chapter"])
        self.assertEqual(costs["cheap/fp4"]["quantization"], "fp4")
        self.assertEqual(costs["nocache/spot"]["quantization"], "unknown")
        self.assertTrue(costs["nocache/spot"]["spot"])
        self.assertFalse(costs["steady"]["spot"])
        self.assertEqual(
            [item["provider"] for item in result["providers"]],
            ["cheap/fp4", "peaky", "nocache/spot", "steady", "unpriced"],
        )

    def test_applies_time_of_day_overrides_and_describes_them(self) -> None:
        history = chapter("codex:gpt", (100, 60, 10), (200, 0, 50))
        noon = {item["provider"]: item for item in self.estimate(history, NOON)["providers"]}
        peak = {item["provider"]: item for item in self.estimate(history, PEAK)["providers"]}

        self.assertEqual(noon["peaky"]["prices"]["completion"], 1.0)
        self.assertEqual(peak["peaky"]["prices"]["completion"], 2.0)
        self.assertAlmostEqual(peak["peaky"]["cost_per_chapter"], 2 * noon["peaky"]["cost_per_chapter"])
        self.assertEqual(noon["peaky"]["price_note"], "2× Mon–Fri 01:00–04:00 UTC")
        self.assertEqual(noon["steady"]["price_note"], "")
        self.assertFalse(noon["peaky"]["price_override_now"])
        self.assertTrue(peak["peaky"]["price_override_now"])
        # The range is the same whatever the time: off-peak cost first, peak cost second.
        self.assertEqual(noon["peaky"]["cost_range"], peak["peaky"]["cost_range"])
        self.assertAlmostEqual(noon["peaky"]["cost_range"][0], noon["peaky"]["cost_per_chapter"])
        self.assertAlmostEqual(noon["peaky"]["cost_range"][1], peak["peaky"]["cost_per_chapter"])
        self.assertIsNone(noon["steady"]["cost_range"])

    def test_override_windows_wrap_past_midnight(self) -> None:
        late = {"utc_start": 1000, "utc_end": 0}
        self.assertTrue(cost_estimate.override_active(late, datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc)))
        self.assertFalse(cost_estimate.override_active(late, datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)))

    def test_prefers_this_models_history_then_a_providers_own(self) -> None:
        other = chapter("codex:gpt", (1000, 0, 1000), (1000, 0, 1000)) * 3
        mine = chapter(f"openrouter:{MODEL} via steady", (100, 90, 10), (100, 0, 10)) * 5
        result = self.estimate(other + mine + chapter(f"openrouter:{MODEL} via peaky", (100, 0, 10), (100, 0, 10)))

        self.assertEqual(result["basis"]["source"], "model")
        self.assertEqual(result["basis"]["chapters"], 6)
        costs = {item["provider"]: item for item in result["providers"]}
        self.assertEqual(costs["steady"]["estimate_source"], "provider")
        self.assertEqual(costs["steady"]["provider_chapters"], 5)
        self.assertAlmostEqual(costs["steady"]["provider_cache_hit_rate"], 90 / 200)
        self.assertAlmostEqual(costs["steady"]["cost_per_chapter"], 110 * 0.2 + 90 * 0.02 + 20 * 2)
        # One chapter is too few to trust a provider's own numbers.
        self.assertEqual(costs["peaky"]["estimate_source"], "model")
        self.assertEqual(costs["peaky"]["provider_chapters"], 1)

    def test_no_history_leaves_costs_unestimated(self) -> None:
        result = self.estimate([])
        self.assertEqual(result["basis"]["source"], "none")
        self.assertTrue(all(item["cost_per_chapter"] is None for item in result["providers"]))

    def test_reads_rotated_logs_and_keeps_the_most_recent_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "activity.jsonl"
            write_log(log.with_name("activity.1.jsonl"), chapter("old", (10, 0, 1), (10, 0, 1)) * 2)
            write_log(log, chapter("new", (10, 0, 1), (10, 0, 1)))
            self.assertEqual(len(cost_estimate.read_history(log)), 6)
            entries = cost_estimate.read_history(log)
        original = cost_estimate.HISTORY_CHAPTERS
        cost_estimate.HISTORY_CHAPTERS = 2
        try:
            mix = cost_estimate.token_mix(entries)
        finally:
            cost_estimate.HISTORY_CHAPTERS = original
        self.assertEqual(mix["chapters"], 2)
        # Both chapters keep their glossary steps.
        self.assertAlmostEqual(mix["per_chapter"]["glossary"]["uncached"], 10)


if __name__ == "__main__":
    unittest.main()
