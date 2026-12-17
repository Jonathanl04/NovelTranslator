from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import unittest
from unittest.mock import patch

from novel_translator import translation
from novel_translator.errors import AppError
from novel_translator.translation import (
    FLEX_CAPACITY_EXHAUSTED_MESSAGE,
    call_openrouter,
    configured_api_call,
    is_retryable_translation_request_error,
)


REAL_WAIT_OR_ABORT = translation.wait_or_abort


def http_error(status: int) -> AppError:
    return AppError(f"OpenRouter request failed: HTTP {status} {{}}", 502)


class FlexCapacityRetryTests(unittest.TestCase):
    def setUp(self):
        self.waits: list[float] = []
        self.enterContext(
            patch.object(
                translation,
                "wait_or_abort",
                lambda seconds, should_abort: self.waits.append(seconds),
            )
        )

    def call(self, outcomes, service_tier="flex", backend="openrouter", **kwargs):
        """Run configured_api_call against a fake sender that plays out `outcomes`."""
        calls = []

        def fake_send(*args):
            calls.append(args)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with patch.object(translation, "_configured_api_call", fake_send):
            result = configured_api_call(
                call_openrouter,
                "key",
                "openai/gpt-5-mini",
                [],
                "openai",
                backend,
                service_tier=service_tier,
                **kwargs,
            )
        return result, calls

    def test_flex_waits_out_429_502_and_503_with_growing_delays(self):
        result, calls = self.call(
            [http_error(429), http_error(502), http_error(503), {"ok": True}]
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 4)
        self.assertEqual(self.waits, [30, 60, 120])
        # The tier still reaches the real sender on every attempt.
        self.assertTrue(all(args[11] == "flex" for args in calls))

    def test_flex_gives_up_after_the_wait_budget_without_outer_retries(self):
        with self.assertRaises(AppError) as error:
            self.call([http_error(502)] * 50)
        self.assertTrue(str(error.exception).startswith(FLEX_CAPACITY_EXHAUSTED_MESSAGE))
        self.assertLessEqual(sum(self.waits), translation.FLEX_CAPACITY_WAIT_SECONDS)
        self.assertEqual(self.waits[:5], [30, 60, 120, 240, 300])
        self.assertEqual(set(self.waits[4:]), {300})
        self.assertFalse(is_retryable_translation_request_error(error.exception))

    def test_other_errors_are_not_waited_out(self):
        with self.assertRaises(AppError):
            self.call([AppError("OpenRouter request failed: HTTP 400 {}", 502)])
        self.assertEqual(self.waits, [])

    def test_default_tier_and_codex_keep_single_attempts(self):
        for kwargs in ({"service_tier": "default"}, {"backend": "codex"}):
            with self.assertRaises(AppError):
                self.call([http_error(502), {"ok": True}], **kwargs)
        self.assertEqual(self.waits, [])

    def test_abort_during_wait_stops_the_request(self):
        # The real wait, with an abort already requested.
        with patch.object(translation, "wait_or_abort", REAL_WAIT_OR_ABORT), patch.object(
            translation, "_configured_api_call", side_effect=http_error(429)
        ), self.assertRaises(AppError) as error:
            configured_api_call(
                call_openrouter,
                "key",
                "openai/gpt-5-mini",
                [],
                "openai",
                service_tier="flex",
                should_abort=lambda: True,
            )
        self.assertEqual(str(error.exception), "Bulk translation aborted.")


if __name__ == "__main__":
    unittest.main()
