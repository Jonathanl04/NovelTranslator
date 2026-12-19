import tests  # noqa: F401  (first: points data paths at a temp folder)
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from novel_translator import bulk_translate, codex_backend, settings
from novel_translator.codex_backend import (
    CODEX_INCOMPLETE_STREAM_MESSAGE,
    CODEX_OVERLOADED_MESSAGE,
    CodexService,
    parse_codex_sse,
    CodexUsageLimitError,
    usage_limit_error,
    usage_limit_message,
    wait_out_codex_usage_limit,
)
from novel_translator.errors import AppError
from novel_translator.translation import is_retryable_translation_request_error


class FakeResponse:
    def __init__(self, body, headers=None):
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._body


class UsageLimitParsingTests(unittest.TestCase):
    def test_reads_reset_time_from_body(self):
        error = usage_limit_error(
            FakeResponse({"error": {"type": "usage_limit_reached", "resets_at": 1_900_000_000}})
        )
        self.assertIsInstance(error, CodexUsageLimitError)
        self.assertEqual(error.resets_at, 1_900_000_000)
        self.assertEqual(error.status, 429)

    def test_reads_reset_delay_from_body(self):
        before = time.time()
        error = usage_limit_error(
            FakeResponse({"error": {"type": "usage_limit_reached", "resets_in_seconds": 600}})
        )
        self.assertAlmostEqual(error.resets_at, before + 600, delta=5)

    def test_falls_back_to_the_used_up_window_header(self):
        error = usage_limit_error(
            FakeResponse(
                {"error": {"type": "usage_limit_reached"}},
                {
                    "x-codex-primary-used-percent": "100",
                    "x-codex-primary-reset-at": "1900000000",
                    "x-codex-secondary-used-percent": "40",
                    "x-codex-secondary-reset-at": "1900500000",
                },
            )
        )
        self.assertEqual(error.resets_at, 1_900_000_000)

    def test_other_rate_limits_are_not_usage_limits(self):
        self.assertIsNone(usage_limit_error(FakeResponse({"error": {"type": "rate_limit_exceeded"}})))
        self.assertIsNone(usage_limit_error(FakeResponse("not json")))

    def test_message_says_when_the_limit_resets(self):
        now = 1_900_000_000
        message = usage_limit_message(now + 2 * 3600 + 14 * 60, now=now)
        self.assertIn("Codex usage limit reached. It resets at", message)
        self.assertIn("(in 2h 14m)", message)
        self.assertEqual(usage_limit_message(None), "Codex usage limit reached.")

    def test_usage_limit_is_not_retried_like_a_transient_error(self):
        self.assertFalse(is_retryable_translation_request_error(CodexUsageLimitError(time.time() + 60)))


def sse(*events):
    lines = [f"data: {event}".encode() for event in events]
    return SimpleNamespace(iter_lines=lambda decode_unicode=True: iter(lines))


class StreamInterruptionTests(unittest.TestCase):
    def test_stream_cut_off_by_usage_limit_is_a_usage_limit(self):
        for event in (
            '{"type":"response.failed","response":{"error":{"code":"usage_limit_reached","message":"limit"}}}',
            '{"type":"error","error":{"type":"usage_limit_reached","resets_in_seconds":60}}',
        ):
            with self.subTest(event=event):
                stream = sse('{"type":"response.output_text.delta","delta":"{"}', event)
                with self.assertRaises(CodexUsageLimitError):
                    parse_codex_sse(stream)

    def test_other_stream_failures_are_ordinary_retried_errors(self):
        stream = sse('{"type":"response.failed","response":{"error":{"code":"server_error","message":"boom"}}}')
        with self.assertRaises(AppError) as raised:
            parse_codex_sse(stream)
        self.assertNotIsInstance(raised.exception, CodexUsageLimitError)
        self.assertTrue(is_retryable_translation_request_error(raised.exception))

    def test_overloaded_stream_failures_are_retried(self):
        for event in (
            '{"type":"response.failed","response":{"error":{"code":"server_is_overloaded","message":"busy"}}}',
            '{"type":"error","error":{"type":"slow_down","message":"busy"}}',
            '{"type":"error","error":{"message":"Our servers are currently overloaded. Please try again later."}}',
        ):
            with self.subTest(event=event):
                with self.assertRaises(AppError) as raised:
                    parse_codex_sse(sse('{"type":"response.output_text.delta","delta":"{"}', event))
                self.assertTrue(str(raised.exception).startswith(CODEX_OVERLOADED_MESSAGE))
                self.assertTrue(is_retryable_translation_request_error(raised.exception))

    def test_stream_closed_before_completion_is_retried(self):
        with self.assertRaises(AppError) as raised:
            parse_codex_sse(sse('{"type":"response.output_text.delta","delta":"{"}'))
        self.assertEqual(str(raised.exception), CODEX_INCOMPLETE_STREAM_MESSAGE)
        self.assertTrue(is_retryable_translation_request_error(raised.exception))


class FakeCodex:
    def account(self, refresh_token=False):
        root = SimpleNamespace(type="chatgpt", email="test@example.com", plan_type="plus")
        return SimpleNamespace(account=SimpleNamespace(root=root))

    def models(self):
        model = SimpleNamespace(
            model="gpt-test", display_name="GPT Test", description="", is_default=True, hidden=False
        )
        return SimpleNamespace(data=[model])

    def close(self):
        pass


OK_RESPONSE = {
    "choices": [{"message": {"content": "{}"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2, "cost": 0.0},
}


class LimitedResponses:
    """Refuses the first `refusals` requests with a usage limit."""

    def __init__(self, refusals, resets_in):
        self.refusals = refusals
        self.resets_in = resets_in
        self.calls = 0

    def call(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.refusals:
            raise CodexUsageLimitError(time.time() + self.resets_in)
        return OK_RESPONSE


class CodexServiceLimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(codex_backend, "CODEX_LIMIT_RESET_GRACE_SECONDS", 0))
        self.enterContext(patch.object(codex_backend, "record_llm_usage"))
        self.enterContext(patch.object(codex_backend, "log_request_error"))
        self.enterContext(patch.object(codex_backend, "log_activity"))

    def service(self, responses):
        service = CodexService()
        service._codex = FakeCodex()
        service._responses = responses
        service.usage = lambda refresh=False: {}
        return service

    def call(self, service):
        return service.call("gpt-test", [{"role": "user", "content": "x"}], {"type": "object"})

    def test_without_a_waiter_the_limit_fails_the_request(self):
        responses = LimitedResponses(refusals=1, resets_in=3600)
        service = self.service(responses)
        with self.assertRaises(CodexUsageLimitError) as raised:
            self.call(service)
        self.assertIn("resets at", str(raised.exception))
        self.assertEqual(responses.calls, 1)

    def test_a_waiter_holds_the_request_until_reset_then_retries_it(self):
        responses = LimitedResponses(refusals=1, resets_in=0.4)
        service = self.service(responses)
        events = []
        started = time.monotonic()
        with wait_out_codex_usage_limit(
            lambda: False,
            lambda resume_at: events.append(("wait", resume_at)),
            lambda: events.append(("resume",)),
        ):
            response = self.call(service)
        self.assertIs(response, OK_RESPONSE)
        self.assertEqual(responses.calls, 2)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual([event[0] for event in events], ["wait", "resume"])
        self.assertIsNone(service.limited_until())

    def test_aborting_ends_the_wait(self):
        service = self.service(LimitedResponses(refusals=1, resets_in=3600))
        abort = threading.Event()
        threading.Timer(0.2, abort.set).start()
        with wait_out_codex_usage_limit(abort.is_set, lambda _at: None, lambda: None):
            with self.assertRaises(AppError) as raised:
                self.call(service)
        self.assertEqual(str(raised.exception), "Bulk translation aborted.")

    def test_unknown_reset_time_uses_the_usage_snapshot(self):
        class NoResetResponses(LimitedResponses):
            def call(self, *args, **kwargs):
                self.calls += 1
                raise CodexUsageLimitError(None)

        service = self.service(NoResetResponses(refusals=1, resets_in=0))
        service.usage = lambda refresh=False: {
            "primary": {"used_percent": 100, "resets_at": 1_900_000_000},
            "secondary": {"used_percent": 30, "resets_at": 1_900_900_000},
        }
        with self.assertRaises(CodexUsageLimitError) as raised:
            self.call(service)
        self.assertEqual(raised.exception.resets_at, 1_900_000_000)


class ConcurrentLimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(codex_backend, "CODEX_LIMIT_RESET_GRACE_SECONDS", 0))
        self.enterContext(patch.object(codex_backend, "record_llm_usage"))
        self.enterContext(patch.object(codex_backend, "log_request_error"))
        self.enterContext(patch.object(codex_backend, "log_activity"))

    def test_request_sent_before_the_limit_does_not_end_the_wait(self):
        slow_started = threading.Event()
        finish_slow = threading.Event()
        calls = []

        class Responses:
            def call(self, client, model, messages, *args):
                calls.append(messages[0]["content"])
                if messages[0]["content"] == "slow":
                    slow_started.set()
                    finish_slow.wait(5)
                    return OK_RESPONSE
                if messages[0]["content"] == "limited" and calls.count("limited") == 1:
                    raise CodexUsageLimitError(time.time() + 3600)
                return OK_RESPONSE

        service = CodexService()
        service._codex = FakeCodex()
        service._responses = Responses()
        service.usage = lambda refresh=False: {}
        waits, resumes = [], []

        def call(content, results):
            results.append(service.call("gpt-test", [{"role": "user", "content": content}], {}))

        slow_results, limited_results = [], []
        slow = threading.Thread(target=call, args=("slow", slow_results), daemon=True)
        slow.start()
        self.assertTrue(slow_started.wait(5))

        def limited():
            with wait_out_codex_usage_limit(lambda: False, waits.append, lambda: resumes.append(1)):
                call("limited", limited_results)

        held = threading.Thread(target=limited, daemon=True)
        held.start()
        deadline = time.time() + 5
        while not waits and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(waits), 1)

        # The request sent before the limit finishes fine, but proves nothing.
        finish_slow.set()
        slow.join(5)
        self.assertEqual(slow_results, [OK_RESPONSE])
        time.sleep(1.2)
        self.assertEqual(resumes, [])
        self.assertIsNotNone(service.limited_until())
        self.assertEqual(calls.count("limited"), 1)

        # A request sent after the limit succeeding does end the wait.
        call("fresh", [])
        held.join(5)
        self.assertEqual(resumes, [1])
        self.assertEqual(limited_results, [OK_RESPONSE])
        self.assertEqual(calls.count("limited"), 2)

    def test_concurrent_bulk_chapters_stop_sending_until_reset(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.multiple(settings, DATA_ROOT=Path(temp.name)))
        server_reset = time.time() + 1.0
        lock = threading.Lock()
        log = []  # (sent_at, refused)

        class Responses:
            def call(self, *args, **kwargs):
                now = time.time()
                refused = now < server_reset
                with lock:
                    log.append((now, refused))
                if refused:
                    raise CodexUsageLimitError(server_reset)
                time.sleep(0.05)
                return OK_RESPONSE

        service = CodexService()
        service._codex = FakeCodex()
        service._responses = Responses()
        service.usage = lambda refresh=False: {}

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            service.call("gpt-test", [{"role": "user", "content": "glossary"}], {})
            on_glossary_ready([])
            service.call("gpt-test", [{"role": "user", "content": filename}], {})
            return {"filename": filename}

        config = {"glossary_strategy": "full", "translation_concurrency": 3}
        self.enterContext(patch.object(bulk_translate, "translate_chapter", translate))
        self.enterContext(patch.object(bulk_translate, "load_config", return_value=config))
        bulk_translate.start_bulk_translation(
            "Book", [{"filename": f"{i:03d}.txt", "status": "pending"} for i in range(6)]
        )
        bulk_translate._bulk_workers["Book"].join(10)
        with bulk_translate._bulk_lock:
            state = bulk_translate.load_bulk_state("Book")
        self.assertEqual([item["status"] for item in state["items"]], ["done"] * 6)
        self.assertNotIn("limit_resume_at", state)
        refusals = [sent for sent, refused in log if refused]
        # Only the first request is refused: everything after it waits for the reset.
        self.assertEqual(len(refusals), 1)
        self.assertEqual(sum(1 for _sent, refused in log if not refused), 12)


class BulkLimitWaitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.multiple(settings, DATA_ROOT=Path(temp.name)))
        self.enterContext(patch.object(codex_backend, "log_activity"))

    def test_chapter_shows_limit_wait_then_finishes(self):
        service = CodexService()
        release = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            on_glossary_ready([])
            # Stand in for a Codex request that hit the limit.
            service._limited_until = time.time() + 60
            service._wait_for_limit_reset(codex_backend._limit_waiter.get())
            return {"filename": filename}

        config = {"glossary_strategy": "full", "translation_concurrency": 2}
        self.enterContext(patch.object(bulk_translate, "translate_chapter", translate))
        self.enterContext(patch.object(bulk_translate, "load_config", return_value=config))
        bulk_translate.start_bulk_translation("Book", [{"filename": "000.txt", "status": "pending"}])

        deadline = time.time() + 5
        state = {}
        while time.time() < deadline:
            with bulk_translate._bulk_lock:
                state = bulk_translate.load_bulk_state("Book")
            if state["items"][0].get("phase") == "limit":
                break
            time.sleep(0.02)
        self.assertEqual(state["items"][0]["phase"], "limit")
        self.assertGreater(state["limit_resume_at"], time.time())

        # A request elsewhere succeeding ends the wait.
        service._limited_until = None
        bulk_translate._bulk_workers["Book"].join(5)
        with bulk_translate._bulk_lock:
            state = bulk_translate.load_bulk_state("Book")
        self.assertEqual(state["items"][0]["status"], "done")
        self.assertNotIn("limit_resume_at", state)
        release.set()


if __name__ == "__main__":
    unittest.main()
