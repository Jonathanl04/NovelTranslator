import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novel_translator import codex_backend, settings, translation
from novel_translator.errors import AppError
from novel_translator.failure_log import truncate_text_fields
from novel_translator.jsonl_log import append_jsonl, rotated_path


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class DataIsolationTests(unittest.TestCase):
    def test_suite_never_points_at_the_real_data_folder(self):
        real_data = settings.ROOT / "data"
        for path in (
            settings.DATA_ROOT,
            settings.OUTPUT_ROOT,
            settings.TRANSLATED_ROOT,
            settings.GLOSSARY_ROOT,
            settings.CONFIG_PATH,
            settings.GLOSSARY_PATH,
            settings.LLM_FAILURE_LOG,
            settings.ACTIVITY_LOG,
        ):
            self.assertFalse(
                path.resolve().is_relative_to(real_data.resolve()),
                f"{path} is inside the real data folder; start the test module with `import tests`",
            )


class RotationTests(unittest.TestCase):
    def test_log_rotates_by_size_and_keeps_a_fixed_number_of_old_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "activity.jsonl"
            for index in range(40):
                append_jsonl(path, {"index": index, "padding": "x" * 60}, max_bytes=300, backups=2)
            files = sorted(Path(tmp).iterdir())
            self.assertEqual(
                [file.name for file in files],
                ["activity.1.jsonl", "activity.2.jsonl", "activity.jsonl"],
            )
            for file in files:
                self.assertLessEqual(file.stat().st_size, 300)
            newest = read_jsonl(path)
            previous = read_jsonl(rotated_path(path, 1))
            self.assertEqual(newest[-1]["index"], 39)
            self.assertEqual(previous[-1]["index"] + 1, newest[0]["index"])

    def test_long_text_keeps_its_start_and_end(self):
        text = "a" * 3000 + "b" * 3000
        cut = truncate_text_fields({"choices": [{"message": {"content": text}}]}, limit=100)
        content = cut["choices"][0]["message"]["content"]
        self.assertTrue(content.startswith("a" * 50))
        self.assertTrue(content.endswith("b" * 50))
        self.assertIn("[5900 characters omitted]", content)
        self.assertEqual(truncate_text_fields("short", limit=100), "short")


class TranslationLoggingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.failure_log = self.root / "logs" / "llm_failures.jsonl"
        self.activity_log = self.root / "logs" / "activity.jsonl"
        self.enterContext(patch.multiple(
            settings, DATA_ROOT=self.root, OUTPUT_ROOT=self.root, TRANSLATED_ROOT=self.root,
            GLOSSARY_ROOT=self.root, LLM_FAILURE_LOG=self.failure_log,
            ACTIVITY_LOG=self.activity_log,
        ))
        self.config = {
            "openrouter_api_key": "test", "translation_backend": "codex",
            "translation_model": "deepseek/deepseek-v4-flash", "translation_provider": "deepseek",
            "codex_translation_model": "gpt-terra", "translation_reasoning_effort": "none",
            "codex_fast_mode": False,
        }
        self.enterContext(patch.object(translation, "load_config", return_value=self.config))
        source = self.root / "Book" / "source"
        source.mkdir(parents=True)
        (source / "001.txt").write_text("Title\n天", encoding="utf-8")

    def test_parse_failure_and_retry_name_the_chapter_attempt_and_real_model(self):
        responses = iter([
            {"choices": [{"message": {"content": "not json"}}], "usage": {"prompt_tokens": 5}},
            {
                "choices": [{"message": {"content": json.dumps(
                    {"translated_title": "Title", "translated_body": "Sky."}
                )}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3,
                          "prompt_tokens_details": {"cached_tokens": 4}},
            },
        ])
        with patch.object(translation, "call_codex", lambda *args, **kwargs: next(responses)):
            translation.translate_chapter("Book", "001.txt", populate_glossary=False)

        failures = read_jsonl(self.failure_log)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["event"], "translation_parse_error")
        self.assertEqual(
            {key: failures[0][key] for key in ("novel", "chapter", "kind", "attempt", "model")},
            {"novel": "Book", "chapter": "001.txt", "kind": "translation", "attempt": 1,
             "model": "codex:gpt-terra"},
        )
        self.assertEqual(failures[0]["request"]["model"], "codex:gpt-terra")

        activity = read_jsonl(self.activity_log)
        self.assertEqual([entry["event"] for entry in activity], ["retry", "translation_done"])
        self.assertEqual(activity[0]["attempt"], 1)
        done = activity[1]
        self.assertEqual(done["chapter"], "001.txt")
        self.assertEqual(done["requests"], 2)
        self.assertEqual(done["model"], "codex:gpt-terra")
        self.assertEqual((done["prompt_tokens"], done["cached_tokens"], done["completion_tokens"]), (7, 4, 3))
        self.assertNotIn("attempt", done)

    def test_final_failure_is_logged_once_and_abort_is_not(self):
        with patch.object(
            translation, "call_codex", Mock(side_effect=AppError("Codex request failed: HTTP 400 bad", 502))
        ), patch.object(translation, "REQUEST_RETRY_DELAY_SECONDS", 0):
            with self.assertRaises(AppError):
                translation.translate_chapter("Book", "001.txt", populate_glossary=False)
            with self.assertRaises(AppError):
                translation.translate_chapter(
                    "Book", "001.txt", populate_glossary=False, should_abort=lambda: True
                )
        activity = read_jsonl(self.activity_log)
        # Both retries are used up before the chapter fails, once.
        self.assertEqual(
            [entry["event"] for entry in activity], ["retry", "retry", "chapter_failed"]
        )
        self.assertEqual(activity[2]["attempt"], 3)
        self.assertIn("HTTP 400", activity[2]["error"])


class CodexRequestErrorLoggingTests(unittest.TestCase):
    def test_failed_codex_requests_are_logged_without_the_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            failure_log = Path(tmp) / "llm_failures.jsonl"
            service = codex_backend.CodexService()
            service._client = lambda: None
            service.auth_state = lambda: {"signed_in": True}
            service.models = lambda refresh=False: {"models": [{"id": "gpt-terra"}]}
            service._responses = Mock()
            with patch.object(settings, "LLM_FAILURE_LOG", failure_log):
                for error in (
                    AppError("Codex request failed: HTTP 429 slow down", 502),
                    ConnectionError("Response ended prematurely"),
                ):
                    service._responses.call.side_effect = error
                    with self.assertRaises(AppError):
                        service.call("gpt-terra", [{"role": "user", "content": "secret chapter"}], {})
            entries = read_jsonl(failure_log)
        self.assertEqual([entry["event"] for entry in entries], ["codex_request_error"] * 2)
        self.assertEqual({entry["model"] for entry in entries}, {"codex:gpt-terra"})
        self.assertIn("HTTP 429", entries[0]["error"])
        self.assertIn("Response ended prematurely", entries[1]["error"])
        self.assertNotIn("secret chapter", json.dumps(entries, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
