import tests  # noqa: F401  (first: points data paths at a temp folder)
import copy
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novel_translator import bulk_translate, codex_backend, config as config_module, settings, translation
from novel_translator.errors import AppError

TERMS = ["太玄", "青云", "紫霄", "玄冥", "天枢", "星河"]


def base_config(strategy: str, concurrency: int) -> dict:
    return {
        "openrouter_api_key": "test",
        "translation_backend": "openrouter",
        "glossary_backend": "openrouter",
        "translation_model": "t-model",
        "translation_provider": "p",
        "glossary_model": "g-model",
        "glossary_provider": "p",
        "codex_translation_model": "",
        "codex_glossary_model": "",
        "translation_reasoning_effort": "none",
        "glossary_reasoning_effort": "none",
        "codex_fast_mode": False,
        "glossary_strategy": strategy,
        "translation_concurrency": concurrency,
    }


def read_state(novel: str) -> dict:
    # The worker replaces the state file; on Windows an unlocked read can hit that.
    with bulk_translate._bulk_lock:
        return bulk_translate.load_bulk_state(novel)


def wait_until_idle(novel: str, timeout: float = 10) -> dict:
    deadline = time.time() + timeout
    state = bulk_translate.get_bulk_state(novel)
    while state["running"] and time.time() < deadline:
        time.sleep(0.02)
        state = bulk_translate.get_bulk_state(novel)
    worker = bulk_translate._bulk_workers.get(novel)
    if worker is not None:
        worker.join(timeout)
    return read_state(novel)


class BulkPipelineRequestTests(unittest.TestCase):
    """Pipelined bulk runs must send exactly the requests a sequential run sends."""

    def run_bulk(self, strategy: str, concurrency: int) -> tuple[list[str], int, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Book" / "source"
            source.mkdir(parents=True)
            for index in range(len(TERMS)):
                body = "，".join(TERMS[: index + 1]) + "。"
                (source / f"{index + 1:03d}.txt").write_text(
                    f"第{index + 1}章\n\n{body}", encoding="utf-8"
                )
            requests: list[str] = []
            requests_lock = threading.Lock()
            active = 0
            max_active = 0

            def fake_api_call(call_api, api_key, model, messages, *args, **kwargs):
                nonlocal active, max_active
                user = messages[-1]["content"]
                chapter = next(
                    index for index in range(len(TERMS), 0, -1) if f"第{index}章" in user
                )
                with requests_lock:
                    requests.append(json.dumps([model, messages], ensure_ascii=False))
                if model == "g-model":
                    time.sleep(0.02)
                    updates = [
                        {
                            "source_term": TERMS[chapter - 1],
                            "english_term": f"Term{chapter}",
                            "category": "place",
                            "gender_or_pronoun": "",
                        }
                    ]
                    if chapter > 1:
                        updates.append(
                            {
                                "source_term": TERMS[0],
                                "english_term": "Taixuan",
                                "category": "place",
                                "gender_or_pronoun": f"note {chapter}",
                            }
                        )
                    return {"glossary_updates": updates}
                with requests_lock:
                    active += 1
                    max_active = max(max_active, active)
                # Earlier chapters translate slowest, so pipelined runs finish out of order.
                time.sleep(0.03 * (len(TERMS) - chapter + 1))
                with requests_lock:
                    active -= 1
                return {
                    "translated_title": f"Chapter {chapter}: Title",
                    "translated_body": "Words. " * chapter,
                }

            config = base_config(strategy, concurrency)
            with patch.multiple(
                settings,
                DATA_ROOT=root,
                OUTPUT_ROOT=root,
                TRANSLATED_ROOT=root,
                GLOSSARY_ROOT=root,
                LLM_FAILURE_LOG=root / "failures.jsonl",
                ACTIVITY_LOG=root / "activity.jsonl",
            ), patch.object(translation, "load_config", return_value=config), patch.object(
                bulk_translate, "load_config", return_value=config
            ), patch.object(translation, "configured_api_call", fake_api_call):
                bulk_translate.start_bulk_translation(
                    "Book",
                    [
                        {"filename": f"{index + 1:03d}.txt", "status": "pending"}
                        for index in range(len(TERMS))
                    ],
                )
                state = wait_until_idle("Book")
                glossary = json.loads(
                    (root / "Book" / "glossary" / "glossary.json").read_text(encoding="utf-8")
                )
                activity = [
                    json.loads(line)
                    for line in (root / "activity.jsonl").read_text(encoding="utf-8").splitlines()
                ]
            self.assertEqual([item["status"] for item in state["items"]], ["done"] * len(TERMS))
            chapters = [f"{index + 1:03d}.txt" for index in range(len(TERMS))]
            # Glossary steps log in chapter order; translations can finish in any order,
            # but each is tagged with its own chapter even when they run at once.
            self.assertEqual(
                [entry["chapter"] for entry in activity if entry["event"] == "glossary_done"],
                chapters,
            )
            self.assertEqual(
                sorted(entry["chapter"] for entry in activity if entry["event"] == "translation_done"),
                chapters,
            )
            self.assertEqual(activity[0]["event"], "bulk_started")
            self.assertEqual(activity[-1]["event"], "bulk_finished")
            self.assertEqual(activity[-1]["done"], len(TERMS))
            return sorted(requests), max_active, {"glossary": glossary, "state": state}

    def assert_same_requests(self, strategy: str) -> None:
        sequential, sequential_active, sequential_result = self.run_bulk(strategy, 1)
        pipelined, pipelined_active, pipelined_result = self.run_bulk(strategy, 3)
        self.assertEqual(sequential_active, 1)
        self.assertGreater(pipelined_active, 1)
        self.assertEqual(len(sequential), len(TERMS) * 2)
        self.assertEqual(pipelined, sequential)
        self.assertEqual(pipelined_result["glossary"], sequential_result["glossary"])
        self.assertEqual(
            pipelined_result["state"].get("rolling_glossary"),
            sequential_result["state"].get("rolling_glossary"),
        )

    def test_full_glossary_requests_match_sequential_run(self):
        self.assert_same_requests("full")

    def test_rolling_glossary_requests_match_sequential_run(self):
        self.assert_same_requests("rolling")


class BulkPipelineSchedulingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.multiple(settings, DATA_ROOT=self.root))

    def start(self, translate, concurrency: int, count: int) -> None:
        config = {"glossary_strategy": "full", "translation_concurrency": concurrency}
        self.enterContext(patch.object(bulk_translate, "translate_chapter", translate))
        self.enterContext(patch.object(bulk_translate, "load_config", return_value=config))
        bulk_translate.start_bulk_translation(
            "Book",
            [{"filename": f"{index:03d}.txt", "status": "pending"} for index in range(count)],
        )

    def test_next_glossary_step_waits_for_previous_glossary(self):
        started: list[str] = []
        glossary_gate = threading.Event()
        release = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            started.append(filename)
            if filename == "000.txt":
                self.assertTrue(glossary_gate.wait(5))
            on_glossary_ready([])
            self.assertTrue(release.wait(5))
            return {"filename": filename}

        self.start(translate, concurrency=3, count=2)
        try:
            time.sleep(0.2)
            self.assertEqual(started, ["000.txt"])
            glossary_gate.set()
            deadline = time.time() + 5
            while len(started) < 2 and time.time() < deadline:
                time.sleep(0.01)
            # Chapter 2 starts while chapter 1 is still translating.
            self.assertEqual(started, ["000.txt", "001.txt"])
        finally:
            glossary_gate.set()
            release.set()
        state = wait_until_idle("Book")
        self.assertEqual([item["status"] for item in state["items"]], ["done", "done"])

    def test_one_chapter_runs_its_glossary_step_ahead_of_full_translation_slots(self):
        started: list[str] = []
        translating: list[str] = []
        releases = {f"{index:03d}.txt": threading.Event() for index in range(5)}

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            started.append(filename)
            on_glossary_ready([])
            translating.append(filename)
            self.assertTrue(releases[filename].wait(5))
            return {"filename": filename}

        def wait_for(condition) -> None:
            deadline = time.time() + 5
            while not condition() and time.time() < deadline:
                time.sleep(0.01)

        self.start(translate, concurrency=2, count=5)
        try:
            wait_for(lambda: len(started) == 3)
            time.sleep(0.2)
            # Two translate; the third has its glossary ready and waits for a slot.
            self.assertEqual(started, ["000.txt", "001.txt", "002.txt"])
            self.assertEqual(translating, ["000.txt", "001.txt"])
            self.assertEqual(
                [item["status"] for item in read_state("Book")["items"]],
                ["translating", "translating", "translating", "pending", "pending"],
            )
            self.assertEqual(
                [item["message"] for item in read_state("Book")["items"][:3]],
                [
                    "Translating...",
                    "Translating...",
                    "Glossary ready, waiting for a translation slot...",
                ],
            )
            self.assertEqual(
                [item.get("phase") for item in read_state("Book")["items"][:3]],
                ["translating", "translating", "waiting"],
            )

            releases["000.txt"].set()
            wait_for(lambda: len(started) == 4)
            time.sleep(0.2)
            # The waiting chapter translates at once and the next glossary step starts.
            self.assertEqual(translating, ["000.txt", "001.txt", "002.txt"])
            self.assertEqual(started, ["000.txt", "001.txt", "002.txt", "003.txt"])
            self.assertEqual(read_state("Book")["items"][2]["message"], "Translating...")
            # 000 is done; 003's glossary step finished at once and it waits for a slot.
            self.assertEqual(
                [item.get("phase") for item in read_state("Book")["items"][:4]],
                [None, "translating", "translating", "waiting"],
            )
        finally:
            for release in releases.values():
                release.set()
        state = wait_until_idle("Book")
        self.assertEqual(started, [f"{index:03d}.txt" for index in range(5)])
        self.assertEqual([item["status"] for item in state["items"]], ["done"] * 5)

    def test_no_limit_translates_every_chapter_at_once(self):
        count = 12
        translating: list[str] = []
        release = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            on_glossary_ready([])
            translating.append(filename)
            self.assertTrue(release.wait(5))
            return {"filename": filename}

        self.start(translate, concurrency=0, count=count)
        try:
            deadline = time.time() + 5
            while len(translating) < count and time.time() < deadline:
                time.sleep(0.01)
            # More than the largest fixed limit (8) translate together, none waiting.
            self.assertEqual(len(translating), count)
        finally:
            release.set()
        state = wait_until_idle("Book")
        self.assertEqual([item["status"] for item in state["items"]], ["done"] * count)

    def test_glossary_steps_stay_within_window_of_oldest_unfinished_chapter(self):
        started: list[str] = []
        release = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            started.append(filename)
            on_glossary_ready([])
            if filename == "000.txt":
                self.assertTrue(release.wait(5))
            return {"filename": filename}

        self.start(translate, concurrency=3, count=6)
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                state = read_state("Book")
                if [item["status"] for item in state["items"][1:4]] == ["done"] * 3:
                    break
                time.sleep(0.01)
            time.sleep(0.2)
            # 001-003 finished, but 004 would be 4 past the unfinished 000.
            self.assertEqual(started, ["000.txt", "001.txt", "002.txt", "003.txt"])
            self.assertEqual(
                [item["status"] for item in read_state("Book")["items"]],
                ["translating", "done", "done", "done", "pending", "pending"],
            )
        finally:
            release.set()
        state = wait_until_idle("Book")
        self.assertEqual(started, [f"{index:03d}.txt" for index in range(6)])
        self.assertEqual([item["status"] for item in state["items"]], ["done"] * 6)

    def test_chapters_finishing_during_a_long_glossary_step_are_marked_done(self):
        release_glossary = threading.Event()
        glossary_started = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            if filename == "001.txt":
                glossary_started.set()
                self.assertTrue(release_glossary.wait(5))
            on_glossary_ready([])
            if filename == "000.txt":
                # Finish only once the dispatcher is waiting on 001's glossary.
                self.assertTrue(glossary_started.wait(5))
                time.sleep(0.1)
            return {"filename": filename}

        self.start(translate, concurrency=2, count=2)
        try:
            deadline = time.time() + 5
            while time.time() < deadline and read_state("Book")["items"][0]["status"] != "done":
                time.sleep(0.02)
            # 001's glossary step is still running, yet 000 shows as done.
            self.assertEqual(
                [item["status"] for item in read_state("Book")["items"]], ["done", "translating"]
            )
        finally:
            release_glossary.set()
        state = wait_until_idle("Book")
        self.assertEqual([item["status"] for item in state["items"]], ["done", "done"])

    def test_failure_stops_new_chapters_but_lets_in_flight_ones_finish(self):
        started: list[str] = []
        release = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            started.append(filename)
            on_glossary_ready([])
            if filename == "000.txt":
                self.assertTrue(release.wait(5))
                raise AppError("Translation failed.", 502)
            self.assertTrue(release.wait(5))
            return {"filename": filename}

        self.start(translate, concurrency=2, count=4)
        time.sleep(0.2)
        release.set()
        state = wait_until_idle("Book")
        self.assertTrue(state["aborted"])
        # 002 had its glossary step done and waited for a slot, so it still translates.
        self.assertEqual(started, ["000.txt", "001.txt", "002.txt"])
        self.assertEqual(
            [item["status"] for item in state["items"]],
            ["failed", "done", "done", "pending"],
        )


    def test_chapters_still_translating_after_a_failure_cannot_be_deleted(self):
        from novel_translator import chapters

        self.enterContext(patch.multiple(settings, OUTPUT_ROOT=self.root, TRANSLATED_ROOT=self.root))
        source = self.root / "Book" / "source"
        source.mkdir(parents=True)
        for index in range(3):
            (source / f"{index:03d}.txt").write_text("Title\nBody", encoding="utf-8")
        release = threading.Event()
        failed = threading.Event()

        def translate(novel, filename, on_glossary_ready=None, **kwargs):
            on_glossary_ready([])
            if filename == "000.txt":
                self.assertTrue(failed.wait(5))
                raise AppError("Translation failed.", 502)
            self.assertTrue(release.wait(5))
            return {"filename": filename}

        self.start(translate, concurrency=2, count=3)
        try:
            time.sleep(0.2)
            failed.set()
            deadline = time.time() + 5
            while time.time() < deadline:
                state = read_state("Book")
                if state["aborted"]:
                    break
                time.sleep(0.01)
            self.assertTrue(state["aborted"])
            self.assertEqual(
                [item["status"] for item in state["items"]],
                ["failed", "translating", "translating"],
            )
            self.assertEqual(bulk_translate.queued_chapters("Book"), {"001.txt", "002.txt"})
            with self.assertRaises(AppError) as error:
                chapters.delete_chapters("Book", ["001.txt"])
            self.assertEqual(error.exception.status, 409)
        finally:
            release.set()
        wait_until_idle("Book")
        self.assertEqual(bulk_translate.queued_chapters("Book"), set())


class ConcurrencyConfigTests(unittest.TestCase):
    def test_default_clamp_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            with patch.object(settings, "CONFIG_PATH", path):
                self.assertEqual(config_module.load_config()["translation_concurrency"], 4)
                path.write_text(json.dumps({"translation_concurrency": 50}), encoding="utf-8")
                self.assertEqual(config_module.load_config()["translation_concurrency"], 8)
                for invalid in (-1, 9, "3", True):
                    with self.assertRaises(AppError):
                        config_module.save_config({"translation_concurrency": invalid})
                saved = config_module.save_config({"translation_concurrency": 5})
                self.assertEqual(saved["translation_concurrency"], 5)
                self.assertEqual(config_module.public_config()["translation_concurrency"], 5)
                unlimited = config_module.save_config({"translation_concurrency": 0})
                self.assertEqual(unlimited["translation_concurrency"], 0)
                self.assertEqual(config_module.load_config()["translation_concurrency"], 0)


class RateLimitRetryTests(unittest.TestCase):
    def test_rate_limited_translation_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Book" / "source"
            source.mkdir(parents=True)
            (source / "001.txt").write_text("Title\n天", encoding="utf-8")
            call = Mock(
                side_effect=[
                    AppError("OpenRouter request failed: HTTP 429 slow down", 502),
                    {"translated_title": "Title", "translated_body": "Sky."},
                ]
            )
            with patch.multiple(
                settings, DATA_ROOT=root, OUTPUT_ROOT=root, TRANSLATED_ROOT=root, GLOSSARY_ROOT=root
            ), patch.object(
                translation, "load_config", return_value=base_config("full", 3)
            ), patch.object(translation, "RATE_LIMIT_RETRY_DELAY_SECONDS", 0):
                result = translation.translate_chapter(
                    "Book", "001.txt", call, populate_glossary=False
                )
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0], call.call_args_list[1])

    def test_overloaded_translation_is_retried_after_growing_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Book" / "source"
            source.mkdir(parents=True)
            (source / "001.txt").write_text("Title\n天", encoding="utf-8")
            overloaded = AppError(
                f"{codex_backend.CODEX_OVERLOADED_MESSAGE} Our servers are currently overloaded.", 503
            )
            call = Mock(
                side_effect=[
                    overloaded,
                    overloaded,
                    {"translated_title": "Title", "translated_body": "Sky."},
                ]
            )
            waits = []
            with patch.multiple(
                settings, DATA_ROOT=root, OUTPUT_ROOT=root, TRANSLATED_ROOT=root, GLOSSARY_ROOT=root
            ), patch.object(
                translation, "load_config", return_value=base_config("full", 3)
            ), patch.object(
                translation, "wait_or_abort", side_effect=lambda seconds, _abort: waits.append(seconds)
            ):
                result = translation.translate_chapter(
                    "Book", "001.txt", call, populate_glossary=False
                )
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 3)
        delay = translation.REQUEST_RETRY_DELAY_SECONDS
        self.assertEqual(waits, [delay, 2 * delay])

    def run_translation(self, call, populate_glossary=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Book" / "source"
            source.mkdir(parents=True)
            (source / "001.txt").write_text("Title\n天", encoding="utf-8")
            with patch.multiple(
                settings, DATA_ROOT=root, OUTPUT_ROOT=root, TRANSLATED_ROOT=root, GLOSSARY_ROOT=root
            ), patch.object(
                translation, "load_config", return_value=base_config("full", 3)
            ), patch.object(translation, "REQUEST_RETRY_DELAY_SECONDS", 0):
                return translation.translate_chapter(
                    "Book", "001.txt", call, populate_glossary=populate_glossary
                )

    def test_any_server_error_uses_up_both_retries(self):
        for error in (
            AppError("Codex request failed: HTTP 502 bad gateway", 502),
            AppError("Codex request failed: something new went wrong", 502),
            AppError("OpenRouter request failed: HTTP 400 bad request", 502),
        ):
            with self.subTest(error=str(error)):
                call = Mock(side_effect=error)
                with self.assertRaises(AppError) as raised:
                    self.run_translation(call)
                self.assertIs(raised.exception, error)
                self.assertEqual(call.call_count, translation.TRANSLATION_JSON_RETRIES + 1)

    def test_limits_and_local_errors_are_not_retried(self):
        for error in (
            codex_backend.CodexUsageLimitError(None),
            AppError(f"{translation.FLEX_CAPACITY_EXHAUSTED_MESSAGE} for 30 minutes: HTTP 503", 502),
            AppError("Reasoning effort must be 'none', 'low', 'medium', or 'high'."),
        ):
            with self.subTest(error=str(error)):
                call = Mock(side_effect=error)
                with self.assertRaises(AppError):
                    self.run_translation(call)
                self.assertEqual(call.call_count, 1)

    def test_translation_missing_a_field_is_sent_back_to_fix(self):
        call = Mock(
            side_effect=[
                {"translated_title": "Title"},
                {"translated_title": "Title", "translated_body": "Sky."},
            ]
        )
        result = self.run_translation(call)
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 2)
        first, second = (c.args[2] for c in call.call_args_list)
        self.assertEqual(second[: len(first)], first)
        self.assertEqual(second[-2], {"role": "assistant", "content": '{"translated_title": "Title"}'})
        self.assertIn("missing translated_body", second[-1]["content"])

    def test_glossary_missing_its_field_is_sent_back_to_fix(self):
        call = Mock(
            side_effect=[
                {"something_else": []},
                {"glossary_updates": []},
                {"translated_title": "Title", "translated_body": "Sky."},
            ]
        )
        result = self.run_translation(call, populate_glossary=True)
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 3)
        first, second = (c.args[2] for c in call.call_args_list[:2])
        self.assertEqual(second[: len(first)], first)
        self.assertEqual(second[-2]["role"], "assistant")
        self.assertIn("missing glossary_updates", second[-1]["content"])

    def test_answer_without_content_is_asked_for_again_unchanged(self):
        call = Mock(
            side_effect=[
                {"choices": []},
                {"translated_title": "Title", "translated_body": "Sky."},
            ]
        )
        result = self.run_translation(call)
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0], call.call_args_list[1])

    def test_cut_off_glossary_request_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Book" / "source"
            source.mkdir(parents=True)
            (source / "001.txt").write_text("Title\n天", encoding="utf-8")
            call = Mock(
                side_effect=[
                    AppError(codex_backend.CODEX_INCOMPLETE_STREAM_MESSAGE, 502),
                    {"glossary_updates": []},
                    {"translated_title": "Title", "translated_body": "Sky."},
                ]
            )
            with patch.multiple(
                settings, DATA_ROOT=root, OUTPUT_ROOT=root, TRANSLATED_ROOT=root, GLOSSARY_ROOT=root
            ), patch.object(
                translation, "load_config", return_value=base_config("full", 3)
            ), patch.object(translation, "REQUEST_RETRY_DELAY_SECONDS", 0):
                result = translation.translate_chapter("Book", "001.txt", call, populate_glossary=True)
        self.assertIn("Sky.", result["translated"])
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[0], call.call_args_list[1])


if __name__ == "__main__":
    unittest.main()
