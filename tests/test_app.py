from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import tempfile
import threading
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import app
from novel_translator import openrouter, settings, translation
from novel_translator.codex_backend import (
    CODEX_PREMATURE_RESPONSE_MESSAGE,
    CODEX_TIMEOUT_MESSAGE,
    direct_responses_payload,
    parse_codex_sse,
)
from novel_translator.server import acquire_server_lock, release_server_lock
from novel_translator.translation import (
    codex_cache_key,
    configured_api_call,
    is_retryable_translation_request_error,
)


def frontend_source() -> str:
    src = Path(__file__).resolve().parents[1] / "frontend" / "src"
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(src.rglob("*.ts*")))


# The models a test config selects must be in its added models to stay selected.
DEEPSEEK_ADDED_MODELS = [
    {"model": "deepseek/deepseek-v4-flash", "provider": "deepseek"},
    {"model": "deepseek/deepseek-v4-pro", "provider": "deepseek"},
]


class TranslatorAppTests(unittest.TestCase):
    def test_load_config_defaults_to_openrouter_and_preserves_codex_choices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"api_key": "legacy"}), encoding="utf-8")
            with patch.object(settings, "CONFIG_PATH", path):
                loaded = app.load_config()
                self.assertEqual(loaded["translation_backend"], "openrouter")
                self.assertEqual(loaded["glossary_backend"], "openrouter")
                self.assertEqual(loaded["glossary_strategy"], "full")
                self.assertFalse(loaded["codex_fast_mode"])

                saved = app.save_config(
                    {
                        "translation_backend": "codex",
                        "glossary_backend": "openrouter",
                        "codex_translation_model": "gpt-test",
                        "codex_fast_mode": True,
                    }
                )

            self.assertEqual(saved["translation_backend"], "codex")
            self.assertEqual(saved["codex_translation_model"], "gpt-test")
            self.assertTrue(saved["codex_fast_mode"])
            self.assertEqual(saved["openrouter_api_key"], "legacy")

    def test_configured_api_call_routes_codex_without_openrouter_fallback(self) -> None:
        expected = {"choices": []}
        with patch("novel_translator.translation.call_codex", return_value=expected) as call:
            result = configured_api_call(
                app.call_openrouter,
                "openrouter-secret",
                "openrouter/model",
                [{"role": "user", "content": "hello"}],
                "provider",
                "codex",
                "gpt-test",
                {"type": "object"},
                "cache-key",
                "low",
                True,
            )

        self.assertIs(result, expected)
        call.assert_called_once_with(
            "gpt-test",
            [{"role": "user", "content": "hello"}],
            {"type": "object"},
            "cache-key",
            "low",
            True,
        )

    def test_codex_cache_key_is_stable_per_book_and_workload(self) -> None:
        glossary_key = codex_cache_key("Book", "glossary")

        self.assertEqual(glossary_key, codex_cache_key("Book", "glossary"))
        self.assertNotEqual(glossary_key, codex_cache_key("Book", "translation"))
        self.assertNotEqual(glossary_key, codex_cache_key("Other Book", "glossary"))
        self.assertLessEqual(len(glossary_key), 64)

    def test_translation_request_retry_recognizes_transient_errors(self) -> None:
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError(CODEX_TIMEOUT_MESSAGE, 502)
            )
        )
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError("OpenRouter request timed out.", 502)
            )
        )
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError(CODEX_PREMATURE_RESPONSE_MESSAGE, 502)
            )
        )
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError("Codex request failed: HTTP 503 service unavailable", 502)
            )
        )
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError("OpenRouter request failed: HTTP 503", 502)
            )
        )
        self.assertTrue(
            is_retryable_translation_request_error(
                app.AppError("Codex request failed: HTTP 502 bad gateway", 502)
            )
        )

    def test_codex_stream_timeouts_and_dropped_connections_are_retryable(self) -> None:
        import requests
        from urllib3.exceptions import ReadTimeoutError

        from novel_translator.codex_backend import CodexResponsesAdapter

        # What requests raises when the server stalls mid-stream.
        stalled = requests.ConnectionError(
            ReadTimeoutError(None, None, "Read timed out.")
        )
        dropped = requests.exceptions.ChunkedEncodingError("Connection broken")
        for error in (stalled, dropped):

            class StreamFails:
                status_code = 200

                def iter_lines(self, decode_unicode=True, error=error):
                    yield 'data: {"type": "response.created"}'
                    raise error

            adapter = CodexResponsesAdapter(post=lambda *args, **kwargs: StreamFails())
            adapter._credentials = lambda: ("token", "account")
            with self.assertRaises(app.AppError) as caught:
                adapter.call(SimpleNamespace(account=lambda **kwargs: None), "m", [], {})
            self.assertTrue(is_retryable_translation_request_error(caught.exception))
        self.assertEqual(str(caught.exception).split(":")[0], "Codex connection was lost")

        def refused(*args, **kwargs):
            raise requests.ConnectionError("Connection refused")

        adapter = CodexResponsesAdapter(post=refused)
        adapter._credentials = lambda: ("token", "account")
        with self.assertRaises(app.AppError) as caught:
            adapter.call(SimpleNamespace(account=lambda **kwargs: None), "m", [], {})
        self.assertTrue(is_retryable_translation_request_error(caught.exception))

    def test_codex_model_refresh_preserves_stale_catalog_on_failure(self) -> None:
        model = SimpleNamespace(
            model="gpt-test",
            display_name="GPT Test",
            description="Test model",
            is_default=True,
            hidden=False,
        )
        root = SimpleNamespace(type="chatgpt", email="test@example.com", plan_type="plus")

        class FakeCodex:
            def __init__(self) -> None:
                self.fail = False

            def account(self):
                return SimpleNamespace(account=SimpleNamespace(root=root))

            def models(self):
                if self.fail:
                    raise RuntimeError("catalog unavailable")
                return SimpleNamespace(data=[model])

        service = app.CodexService()
        service._codex = FakeCodex()
        fresh = service.models(refresh=True)
        service._codex.fail = True
        stale = service.models(refresh=True)

        self.assertEqual(fresh["models"][0]["id"], "gpt-test")
        self.assertTrue(stale["stale"])
        self.assertIn("catalog unavailable", stale["error"])
        self.assertEqual(stale["models"], fresh["models"])

    def test_codex_usage_reports_remaining_windows_and_optional_credits(self) -> None:
        window = SimpleNamespace(used_percent=25, window_duration_mins=300, resets_at=1234)
        root = SimpleNamespace(type="chatgpt", email="test@example.com", plan_type="plus")
        credits = SimpleNamespace(model_dump=lambda **_: {"balance": "10", "hasCredits": True})
        snapshot = SimpleNamespace(
            plan_type="plus",
            limit_name="Codex",
            primary=window,
            secondary=None,
            rate_limit_reached_type=None,
            credits=credits,
            individual_limit=None,
        )

        class FakeCodex:
            def account(self):
                return SimpleNamespace(account=SimpleNamespace(root=root))

        service = app.CodexService()
        service._codex = FakeCodex()
        service._read_rate_limits = lambda: SimpleNamespace(rate_limits=snapshot)
        usage = service.usage(refresh=True)

        self.assertEqual(usage["primary"]["remaining_percent"], 75)
        self.assertEqual(usage["primary"]["window_duration_mins"], 300)
        self.assertEqual(usage["credits"]["balance"], "10")

    def test_codex_call_uses_direct_responses_adapter(self) -> None:
        app.reset_usage()
        self.addCleanup(app.reset_usage)
        model = SimpleNamespace(
            model="gpt-test",
            display_name="GPT Test",
            description="Test model",
            is_default=True,
            hidden=False,
        )
        root = SimpleNamespace(type="chatgpt", email="test@example.com", plan_type="plus")
        seen = {}

        class FakeCodex:
            def account(self):
                return SimpleNamespace(account=SimpleNamespace(root=root))

            def models(self):
                return SimpleNamespace(data=[model])

        class FakeResponses:
            def call(
                self,
                client,
                selected_model,
                messages,
                output_schema,
                cache_key="",
                reasoning_effort="none",
                fast_mode=False,
            ):
                seen["client"] = client
                seen["model"] = selected_model
                seen["messages"] = messages
                seen["output_schema"] = output_schema
                seen["cache_key"] = cache_key
                seen["reasoning_effort"] = reasoning_effort
                seen["fast_mode"] = fast_mode
                return {
                    "choices": [{"message": {"content": '{"translated_name":"Test"}'}}],
                    "usage": {
                        "prompt_tokens": 20,
                        "completion_tokens": 7,
                        "total_tokens": 27,
                        "cost": 0.0,
                    },
                }

        service = app.CodexService()
        service._codex = FakeCodex()
        service._responses = FakeResponses()
        self.addCleanup(service.close)
        service.usage = lambda refresh=False: {}
        response = service.call(
            "gpt-test",
            [{"role": "user", "content": "Translate this"}],
            {"type": "object"},
            "cache-key",
            fast_mode=True,
        )

        self.assertIs(seen["client"], service._codex)
        self.assertEqual(seen["model"], "gpt-test")
        self.assertEqual(seen["messages"], [{"role": "user", "content": "Translate this"}])
        self.assertEqual(seen["output_schema"], {"type": "object"})
        self.assertEqual(seen["cache_key"], "cache-key")
        self.assertEqual(seen["reasoning_effort"], "none")
        self.assertTrue(seen["fast_mode"])
        self.assertEqual(response["usage"]["total_tokens"], 27)

    def test_direct_codex_payload_has_no_tools_and_uses_lowest_reasoning(self) -> None:
        schema = {"type": "object", "properties": {"result": {"type": "string"}}}
        payload = direct_responses_payload(
            "gpt-test",
            [
                {"role": "system", "content": "Translate accurately."},
                {"role": "user", "content": "Text"},
            ],
            schema,
            "cache-key",
        )

        self.assertEqual(
            payload["input"][0],
            {"role": "developer", "content": [{"type": "input_text", "text": "Translate accurately."}]},
        )
        self.assertEqual(payload["input"][1]["role"], "user")
        self.assertNotIn("Translate accurately.", payload["instructions"])
        self.assertEqual(payload["reasoning"]["effort"], "none")
        self.assertFalse(payload["text"]["format"]["strict"])
        self.assertEqual(payload["text"]["format"]["schema"], schema)
        self.assertNotIn("tools", payload)
        self.assertNotIn("service_tier", payload)
        self.assertEqual(payload["prompt_cache_key"], "cache-key")

        fast_payload = direct_responses_payload(
            "gpt-test", [], schema, fast_mode=True
        )
        self.assertEqual(fast_payload["service_tier"], "priority")

        for effort in ("low", "medium", "high"):
            reasoning_payload = direct_responses_payload(
                "gpt-test", [], schema, reasoning_effort=effort
            )
            self.assertEqual(reasoning_payload["reasoning"]["effort"], effort)

    def test_direct_codex_stream_reports_responses_usage(self) -> None:
        events = [
            b'data: {"type":"response.output_text.delta","delta":"{\\"result\\":\\"ok\\"}"}',
            b'data: {"type":"response.completed","response":{"usage":{"input_tokens":12,"input_tokens_details":{"cached_tokens":8},"output_tokens":3,"total_tokens":15}}}',
            b"data: [DONE]",
        ]
        response = SimpleNamespace(iter_lines=lambda decode_unicode=True: iter(events))

        parsed = parse_codex_sse(response)

        self.assertEqual(parsed["choices"][0]["message"]["content"], '{"result":"ok"}')
        self.assertEqual(parsed["usage"]["prompt_tokens"], 12)
        self.assertEqual(parsed["usage"]["total_tokens"], 15)
        self.assertEqual(parsed["usage"]["prompt_tokens_details"]["cached_tokens"], 8)

    def test_successful_codex_login_is_not_failed_by_usage_refresh(self) -> None:
        service = app.CodexService()
        handle = SimpleNamespace(wait=lambda: SimpleNamespace(success=True, error=None))
        service.models = lambda refresh=False: {"models": []}

        def fail_usage(refresh=False):
            raise RuntimeError("usage unavailable")

        service.usage = fail_usage
        service._login_handle = handle
        service._wait_for_login(handle)

        self.assertEqual(service._login_status, "signed_in")
        self.assertEqual(service._login_error, "")

    def test_translation_prompt_only_includes_chapter_glossary_matches(self) -> None:
        glossary = [
            {
                "source_term": "太玄界",
                "english_term": "Taixuan Realm",
                "category": "place",
                "gender_or_pronoun": "",
            },
            {
                "source_term": "陆阳",
                "english_term": "Lu Yang",
                "category": "character",
                "gender_or_pronoun": "male",
            },
            {
                "source_term": "灵根",
                "english_term": "spiritual root",
                "category": "cultivation",
                "gender_or_pronoun": "",
            },
            {
                "source_term": "单身灵根",
                "english_term": "single-body spiritual root",
                "category": "cultivation",
                "gender_or_pronoun": "it",
            },
            {
                "source_term": "青锋剑",
                "english_term": "Green Edge Sword",
                "category": "artifact",
                "gender_or_pronoun": "it",
            },
        ]

        translation = app.build_messages(
            "第1章 太玄界", "陆阳是单身灵根。", glossary
        )[0]["content"]
        glossary_messages = "\n".join(
            message["content"] for message in app.build_glossary_messages("第1章", "正文", glossary)
        )

        self.assertTrue(translation.startswith(app.SHARED_PROMPT_PREFIX))
        self.assertTrue(glossary_messages.startswith(app.SHARED_PROMPT_PREFIX))
        self.assertIn("Taixuan Realm", translation)
        self.assertIn("Lu Yang pronoun=male", translation)
        self.assertIn("spiritual root", translation)
        self.assertIn("single-body spiritual root pronoun=it", translation)
        self.assertNotIn("Green Edge Sword", translation)
        self.assertIn("Green Edge Sword", glossary_messages)

    def test_translation_prompt_uses_empty_glossary_text_when_no_entries_match(self) -> None:
        glossary = [
            {
                "source_term": "太玄界",
                "english_term": "Taixuan Realm",
                "category": "place",
                "gender_or_pronoun": "",
            }
        ]

        translation = app.build_messages("第1章", "正文", glossary)[0]["content"]

        self.assertIn("No established glossary entries yet.", translation)
        self.assertNotIn("Taixuan Realm", translation)

    def test_glossary_prompt_omits_category_annotation(self) -> None:
        glossary = [
            {
                "source_term": "太玄界",
                "english_term": "Taixuan Realm",
                "category": "place",
                "gender_or_pronoun": "",
            }
        ]

        self.assertEqual(app.glossary_prompt(glossary), "太玄界 => Taixuan Realm")

    def test_lists_novels_and_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_Chapter.txt").write_text("第1章\n\n正文", encoding="utf-8")
            (translated / "Book" / "translated").mkdir(parents=True)
            (translated / "Book" / "translated" / "001_Chapter.txt").write_text(
                "Chapter 1\n\nBody\n", encoding="utf-8"
            )

            self.assertEqual(app.list_novels(output), ["Book"])
            chapters = app.list_chapters("Book", output, translated)

            self.assertEqual(chapters[0]["filename"], "001_Chapter.txt")
            self.assertEqual(chapters[0]["title"], "001 Chapter 1")
            self.assertTrue(chapters[0]["translated"])

    def test_lists_chapters_in_numeric_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            for name in ["099_Chapter.txt", "1000_Chapter.txt", "100_Chapter.txt"]:
                (novel_dir / name).write_text("第1章\n\n正文", encoding="utf-8")

            chapters = app.list_chapters("Book", output)

            self.assertEqual(
                [chapter["filename"] for chapter in chapters],
                ["099_Chapter.txt", "100_Chapter.txt", "1000_Chapter.txt"],
            )

    def test_list_chapters_reuses_persisted_chapter_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            source_dir = output / "Book" / "source"
            translated_dir = translated / "Book" / "translated"
            source_dir.mkdir(parents=True)
            translated_dir.mkdir(parents=True)
            (source_dir / "001_Source.txt").write_text("第1章\n\n正文", encoding="utf-8")
            (translated_dir / "001_Source.txt").write_text("Chapter 1\n\nBody", encoding="utf-8")

            expected = app.list_chapters("Book", output, translated)

            self.assertTrue((output / "Book" / "chapter_index.json").is_file())
            with patch(
                "novel_translator.chapters.chapter_label",
                side_effect=AssertionError("index was rebuilt"),
            ):
                self.assertEqual(app.list_chapters("Book", output, translated), expected)

    def test_list_chapters_rebuilds_index_when_source_files_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            source_dir = output / "Book" / "source"
            source_dir.mkdir(parents=True)
            (source_dir / "001_Source.txt").write_text("第1章\n\n正文", encoding="utf-8")
            app.list_chapters("Book", output)

            (source_dir / "002_Source.txt").write_text("第2章\n\n正文", encoding="utf-8")

            self.assertEqual(
                [chapter["filename"] for chapter in app.list_chapters("Book", output)],
                ["001_Source.txt", "002_Source.txt"],
            )

    def test_write_translation_updates_persisted_chapter_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            source_dir = output / "Book" / "source"
            source_dir.mkdir(parents=True)
            (source_dir / "001_Source.txt").write_text("第1章\n\n正文", encoding="utf-8")

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ):
                self.assertFalse(app.list_chapters("Book")[0]["translated"])
                app.write_translation("Book", "001_Source.txt", "Chapter 1", "Body")
                chapter = app.list_chapters("Book")[0]

            self.assertTrue(chapter["translated"])
            self.assertEqual(chapter["title"], "001 Chapter 1")
            self.assertGreater(chapter["translated_size"], 0)

    def test_novel_metadata_includes_cover_url_when_cover_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            novel_dir = output / "Book One" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "cover.jpg").write_bytes(b"cover")
            (output / "Book One" / "metadata.json").write_text(
                json.dumps({"source_url": "https://uukanshu.cc/book/26855/"}),
                encoding="utf-8",
            )

            metadata = app.novel_metadata("Book One", output)

            self.assertEqual(app.cover_path("Book One", output), novel_dir / "cover.jpg")
            self.assertEqual(metadata["name"], "Book One")
            self.assertEqual(metadata["translated_name"], "Book One")
            self.assertRegex(metadata["cover_url"], r"^/api/cover\?novel=Book%20One&v=\d+$")
            self.assertEqual(metadata["source_url"], "https://uukanshu.cc/book/26855/")

    def test_library_metadata_returns_all_books_in_one_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            for name in ("Book One", "Book Two"):
                source = output / name / "source"
                source.mkdir(parents=True)
                (source / "001_Chapter.txt").write_text("Chapter\n\nBody", encoding="utf-8")
            (output / "Book Two" / "source" / "cover.jpg").write_bytes(b"cover")

            library = app.library_metadata(output)

            self.assertEqual(library["novels"], ["Book One", "Book Two"])
            self.assertEqual(set(library["metadata"]), {"Book One", "Book Two"})
            self.assertEqual(library["metadata"]["Book One"]["translated_name"], "Book One")
            self.assertIsNone(library["metadata"]["Book One"]["cover_url"])
            self.assertRegex(
                library["metadata"]["Book Two"]["cover_url"],
                r"^/api/cover\?novel=Book%20Two&v=\d+$",
            )

    def test_library_uses_batch_metadata_with_retries(self) -> None:
        root = Path(__file__).resolve().parents[1]
        api_source = (root / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
        library_source = (root / "frontend" / "src" / "hooks" / "useLibrary.ts").read_text(
            encoding="utf-8"
        )
        server_source = (root / "novel_translator" / "server.py").read_text(encoding="utf-8")

        self.assertIn("/api/novels/metadata", api_source)
        self.assertIn("requestWithRetry<LibraryMetadata>", api_source)
        self.assertIn("api.libraryMetadata()", library_source)
        self.assertNotIn("nextNovels.map(async", library_source)
        self.assertIn('parsed.path == "/api/novels/metadata"', server_source)

    def test_list_novels_queues_new_source_language_name_without_renaming_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            novel_dir = output / "修仙日记" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n正文", encoding="utf-8")

            with patch.object(settings, "DATA_ROOT", root / "data"):
                with patch("novel_translator.bulk_translate._start_worker"):
                    self.assertEqual(app.list_novels(output), ["修仙日记"])

                state = app.load_bulk_state("修仙日记")

            self.assertTrue((output / "修仙日记" / "source").is_dir())
            self.assertFalse((output / "Cultivation Diary").exists())
            self.assertEqual(state["items"][0]["title"], "Book details")
            self.assertEqual(state["items"][0]["mode"], "name")
            self.assertEqual(state["items"][0]["status"], "pending")

    def test_delete_novel_removes_source_translation_glossary_and_bulk_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossary = root / "glossary"
            data = root / "data"
            (output / "Book" / "source").mkdir(parents=True)
            (translated / "Book" / "translated").mkdir(parents=True)
            (glossary / "Book" / "glossary").mkdir(parents=True)
            (data / "bulk").mkdir(parents=True)
            (output / "Book" / "source" / "001.txt").write_text("第1章\n正文", encoding="utf-8")
            (translated / "Book" / "translated" / "001.txt").write_text("Chapter\nBody", encoding="utf-8")
            (glossary / "Book" / "glossary" / "glossary.json").write_text("[]", encoding="utf-8")
            (data / "bulk" / "Book.json").write_text("{}", encoding="utf-8")

            with (
                patch.object(settings, "OUTPUT_ROOT", output),
                patch.object(settings, "TRANSLATED_ROOT", translated),
                patch.object(settings, "GLOSSARY_ROOT", glossary),
                patch.object(settings, "DATA_ROOT", data),
            ):
                self.assertEqual(app.delete_novel("Book"), {"deleted": "Book"})

            self.assertFalse((output / "Book").exists())
            self.assertFalse((translated / "Book").exists())
            self.assertFalse((glossary / "Book").exists())
            self.assertFalse((data / "bulk" / "Book.json").exists())

    def test_delete_chapters_removes_source_and_translation(self) -> None:
        from novel_translator.chapters import delete_chapters

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            (output / "Book" / "source").mkdir(parents=True)
            (translated / "Book" / "translated").mkdir(parents=True)
            for name in ("001_One.txt", "002_Two.txt", "003_Three.txt"):
                (output / "Book" / "source" / name).write_text("第1章\n\n正文", encoding="utf-8")
            (translated / "Book" / "translated" / "002_Two.txt").write_text("Two\n\nBody", encoding="utf-8")

            with (
                patch.object(settings, "OUTPUT_ROOT", output),
                patch.object(settings, "TRANSLATED_ROOT", translated),
                patch.object(settings, "DATA_ROOT", root / "data"),
            ):
                self.assertEqual(len(app.list_chapters("Book")), 3)
                chapters = delete_chapters("Book", ["002_Two.txt", "003_Three.txt"])

                self.assertEqual([chapter["filename"] for chapter in chapters], ["001_One.txt"])
                self.assertEqual(app.list_chapters("Book"), chapters)
            self.assertFalse((output / "Book" / "source" / "002_Two.txt").exists())
            self.assertFalse((translated / "Book" / "translated" / "002_Two.txt").exists())

    def test_delete_chapters_refuses_chapters_queued_for_translation(self) -> None:
        from novel_translator.chapters import delete_chapters

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            (output / "Book" / "source").mkdir(parents=True)
            (output / "Book" / "source" / "001_One.txt").write_text("第1章\n\n正文", encoding="utf-8")
            with (
                patch.object(settings, "OUTPUT_ROOT", output),
                patch.object(settings, "TRANSLATED_ROOT", root / "translated"),
                patch.object(settings, "DATA_ROOT", root / "data"),
            ):
                queued = {"filename": "001_One.txt", "title": "One", "status": "pending", "mode": "only"}
                app.save_bulk_state("Book", {"running": True, "aborted": False, "items": [queued]})
                with self.assertRaises(app.AppError) as raised:
                    delete_chapters("Book", ["001_One.txt"])
                self.assertEqual(raised.exception.status, 409)

                # Leftovers from an aborted queue do not block deletion.
                app.save_bulk_state("Book", {"running": False, "aborted": True, "items": [queued]})
                self.assertEqual(delete_chapters("Book", ["001_One.txt"]), [])

    def test_delete_chapters_rejects_unknown_chapter(self) -> None:
        from novel_translator.chapters import delete_chapters

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            (output / "Book" / "source").mkdir(parents=True)
            with patch.object(settings, "OUTPUT_ROOT", output):
                with self.assertRaises(app.AppError):
                    delete_chapters("Book", ["../escape.txt"])
                with self.assertRaises(app.AppError):
                    delete_chapters("Book", ["404_Missing.txt"])

    def test_delete_novel_rejects_missing_book(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            with patch.object(settings, "OUTPUT_ROOT", output):
                with self.assertRaises(app.AppError) as caught:
                    app.delete_novel("Missing")

            self.assertEqual(caught.exception.status, 404)

    def test_build_translated_epub_includes_toc_links_chapters_and_cover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            novel_dir = output / "Book One" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "cover.jpg").write_bytes(b"cover")
            (novel_dir / "001_Source.txt").write_text("第1章\n\n正文", encoding="utf-8")
            (novel_dir / "002_Source.txt").write_text("第2章\n\n正文", encoding="utf-8")
            (translated / "Book One" / "translated").mkdir(parents=True)
            (translated / "Book One" / "translated" / "001_Source.txt").write_text(
                "Chapter 1\n\nFirst paragraph.\n\nSecond paragraph.", encoding="utf-8"
            )
            (translated / "Book One" / "translated" / "002_Source.txt").write_text(
                "Chapter 2\n\nAnother paragraph.", encoding="utf-8"
            )

            raw, filename = app.build_translated_epub("Book One", output, translated)

            self.assertEqual(filename, "Book One.epub")
            with zipfile.ZipFile(BytesIO(raw)) as epub:
                self.assertEqual(epub.namelist()[0], "mimetype")
                self.assertEqual(epub.read("mimetype"), b"application/epub+zip")
                self.assertEqual(epub.getinfo("mimetype").compress_type, zipfile.ZIP_STORED)
                self.assertEqual(epub.getinfo("OEBPS/nav.xhtml").compress_type, zipfile.ZIP_DEFLATED)
                self.assertIn("OEBPS/images/cover.jpg", epub.namelist())
                self.assertEqual(epub.read("OEBPS/images/cover.jpg"), b"cover")
                nav = epub.read("OEBPS/nav.xhtml").decode("utf-8")
                toc = epub.read("OEBPS/toc.ncx").decode("utf-8")
                opf = epub.read("OEBPS/content.opf").decode("utf-8")

                self.assertIn('href="chapters/chapter-0001.xhtml"', nav)
                self.assertIn(">Chapter 1<", nav)
                self.assertIn('src="chapters/chapter-0002.xhtml"', toc)
                self.assertIn('properties="cover-image"', opf)
                self.assertIn("First paragraph.", epub.read("OEBPS/chapters/chapter-0001.xhtml").decode("utf-8"))

    def test_build_translated_epub_uses_cached_translated_novel_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            novel_dir = output / "修仙日记" / "source"
            novel_dir.mkdir(parents=True)
            (output / "修仙日记" / "metadata.json").write_text(
                json.dumps({"translated_name": "Cultivation Diary"}, ensure_ascii=False),
                encoding="utf-8",
            )
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n正文", encoding="utf-8")
            (translated / "修仙日记" / "translated").mkdir(parents=True)
            (translated / "修仙日记" / "translated" / "001_第1章.txt").write_text(
                "Chapter 1\n\nBody.", encoding="utf-8"
            )

            raw, filename = app.build_translated_epub("修仙日记", output, translated)

            self.assertEqual(filename, "Cultivation Diary.epub")
            self.assertTrue((output / "修仙日记" / "source").is_dir())
            with zipfile.ZipFile(BytesIO(raw)) as epub:
                opf = epub.read("OEBPS/content.opf").decode("utf-8")
                nav = epub.read("OEBPS/nav.xhtml").decode("utf-8")
                self.assertIn("<dc:title>Cultivation Diary</dc:title>", opf)
                self.assertIn("<h1>Cultivation Diary</h1>", nav)

    def test_build_translated_epub_requires_translated_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            translated = Path(tmp) / "translated"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_Source.txt").write_text("第1章\n\n正文", encoding="utf-8")

            with self.assertRaises(app.AppError):
                app.build_translated_epub("Book", output, translated)

    def test_translated_path_preserves_layout(self) -> None:
        root = Path("translated-root")

        self.assertEqual(
            app.translated_path("Novel", "001_Title.txt", root),
            root / "Novel" / "translated" / "001_Title.txt",
        )

    def test_parse_translation_response_from_model_message(self) -> None:
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "translated_title": "Chapter 1",
                                "translated_body": "Body",
                            }
                        )
                    }
                }
            ]
        }

        parsed = app.parse_translation_response(payload)

        self.assertEqual(parsed["translated_title"], "Chapter 1")
        self.assertEqual(parsed["translated_body"], "Body")

    def test_records_and_resets_openrouter_usage_cost(self) -> None:
        app.reset_usage()

        app.record_llm_usage(
            "deepseek-v4-flash",
            {
                "usage": {
                    "prompt_cache_hit_tokens": 100,
                    "prompt_cache_miss_tokens": 200,
                    "prompt_tokens": 300,
                    "completion_tokens": 400,
                    "completion_tokens_details": {"reasoning_tokens": 50},
                    "total_tokens": 700,
                    "cost": 0.0123,
                }
            },
        )
        app.record_llm_usage(
            "deepseek-v4-pro",
            {
                "usage": {
                    "prompt_cache_hit_tokens": 10,
                    "prompt_cache_miss_tokens": 20,
                    "prompt_tokens": 30,
                    "completion_tokens": 40,
                    "total_tokens": 70,
                }
            },
        )

        usage = app.current_usage()
        flash = usage["by_model"]["deepseek-v4-flash"]
        pro = usage["by_model"]["deepseek-v4-pro"]
        self.assertEqual(flash["prompt_cache_hit_tokens"], 100)
        self.assertEqual(flash["prompt_cache_miss_tokens"], 200)
        self.assertEqual(flash["prompt_tokens"], 300)
        self.assertEqual(flash["completion_tokens"], 400)
        self.assertEqual(flash["reasoning_tokens"], 50)
        self.assertEqual(flash["total_tokens"], 700)
        self.assertEqual(flash["cost_usd"], 0.0123)
        self.assertEqual(pro["total_tokens"], 70)
        self.assertEqual(pro["cost_usd"], 0.0)
        self.assertEqual(usage["total"]["total_tokens"], 770)
        self.assertEqual(usage["total"]["reasoning_tokens"], 50)
        self.assertEqual(usage["total"]["cost_usd"], 0.0123)
        self.assertEqual(app.reset_usage()["total"]["total_tokens"], 0)

    def test_records_openrouter_usage_cost_for_custom_models(self) -> None:
        app.reset_usage()

        app.record_llm_usage(
            "custom/model",
            {
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                    "cost": 0,
                    "cost_details": {"upstream_inference_cost": 1.5},
                }
            },
        )

        usage = app.current_usage()
        self.assertEqual(usage["by_model"]["custom/model"]["total_tokens"], 15)
        self.assertEqual(usage["by_model"]["custom/model"]["cost_usd"], 1.5)
        self.assertEqual(usage["total"]["cost_usd"], 1.5)

    def test_unchanged_get_json_is_not_sent_again(self) -> None:
        import urllib.request
        from http.server import ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as directory, patch.object(settings, "OUTPUT_ROOT", Path(directory)):
            server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_address[1]}/api/novels"

            with urllib.request.urlopen(url) as response:
                etag = response.headers["ETag"]
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                self.assertTrue(response.read())
            self.assertTrue(etag)

            request = urllib.request.Request(url, headers={"If-None-Match": etag})
            with self.assertRaises(HTTPError) as caught:
                urllib.request.urlopen(request)
            self.assertEqual(caught.exception.code, 304)
            self.assertEqual(caught.exception.read(), b"")

            (Path(directory) / "Book" / "source").mkdir(parents=True)
            with urllib.request.urlopen(request) as response:
                self.assertNotEqual(response.headers["ETag"], etag)

    def test_revision_moves_when_data_changes(self) -> None:
        from novel_translator import revision
        from novel_translator.json_store import write_json

        start = revision.current()
        app.record_llm_usage("test-model", {"usage": {"prompt_tokens": 1}})
        self.addCleanup(app.reset_usage)
        after_usage = revision.current()
        self.assertGreater(after_usage, start)
        with tempfile.TemporaryDirectory() as directory:
            write_json(Path(directory) / "state.json", {"ok": True})
        self.assertGreater(revision.current(), after_usage)

    def test_usage_estimates_codex_cost_from_openrouter_catalog(self) -> None:
        app.reset_usage()
        self.addCleanup(app.reset_usage)
        app.record_llm_usage("codex:new-model-2026-12-01", {"usage": {
            "prompt_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 200},
            "completion_tokens": 300,
            "completion_tokens_details": {"reasoning_tokens": 80},
        }})
        app.record_llm_usage("codex:unlisted-model", {"usage": {"prompt_tokens": 50}})
        app.record_llm_usage("openai/new-model", {"usage": {"prompt_tokens": 1000, "cost": 1.5}})
        catalog = {"data": [{
            "id": "openai/new-model",
            "canonical_slug": "openai/new-model-2026-12-01",
            "pricing": {"prompt": "0.000002", "input_cache_read": "0.0000002", "completion": "0.00001"},
        }, {
            "id": "openai/new-model:batch",
            "canonical_slug": "openai/new-model-2026-12-01",
            "pricing": {"prompt": "0.000001", "input_cache_read": "0.0000001", "completion": "0.000005"},
        }]}
        responses = []
        handler = SimpleNamespace(json=responses.append)

        with (
            patch.object(openrouter, "_pricing_catalog", {}),
            patch.object(openrouter, "_pricing_expires_at", 0),
            patch.object(openrouter.urllib.request, "urlopen", return_value=BytesIO(json.dumps(catalog).encode())) as fetch,
        ):
            app.Handler.handle_usage(handler, "GET")
            app.Handler.handle_usage(handler, "GET")
            app.Handler.handle_usage(handler, "POST")
            app.Handler.handle_usage(handler, "GET")

        fetch.assert_called_once()
        estimates = responses[0]["codex_api_estimates"]
        self.assertAlmostEqual(estimates["new-model-2026-12-01"], 0.00464)
        self.assertIsNone(estimates["unlisted-model"])
        self.assertEqual(len(estimates), 2)
        self.assertEqual(responses[0]["total"]["cost_usd"], 1.5)
        self.assertEqual(responses[1], responses[0])
        self.assertEqual(responses[2]["codex_api_estimates"], {})
        self.assertEqual(responses[3], responses[2])

    def test_records_openrouter_cost_without_double_counting_upstream_cost(self) -> None:
        app.reset_usage()

        app.record_llm_usage(
            "custom/model",
            {
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                    "cost": 0.25,
                    "cost_details": {"upstream_inference_cost": 0.26},
                }
            },
        )

        self.assertEqual(app.current_usage()["total"]["cost_usd"], 0.25)

    def test_parse_translation_response_rejects_malformed_json(self) -> None:
        payload = {"choices": [{"message": {"content": "not json"}}]}

        with self.assertRaises(app.AppError):
            app.parse_translation_response(payload)

    def test_call_openrouter_uses_300_second_timeout(self) -> None:
        from novel_translator.openrouter import OPENROUTER_TIMEOUT_SECONDS

        seen = {}

        def fake_opener(request, timeout: int):
            seen["timeout"] = timeout
            raise TimeoutError("The read operation timed out")

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "LLM_FAILURE_LOG", Path(tmp) / "llm_failures.jsonl"
        ):
            with self.assertRaises(app.AppError):
                app.call_openrouter("secret", "deepseek-v4-flash", [], fake_opener)

        self.assertEqual(OPENROUTER_TIMEOUT_SECONDS, 300)
        self.assertEqual(seen["timeout"], 300)

    def test_call_openrouter_uses_configured_openrouter_model_id_with_same_parameters(self) -> None:
        seen = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return b'{"usage": {"prompt_tokens": 1}}'

        def fake_opener(request, timeout: int):
            seen["url"] = request.full_url
            seen["payload"] = json.loads(request.data.decode("utf-8"))
            seen["authorization"] = request.headers["Authorization"]
            return FakeResponse()

        app.call_openrouter(
            "secret",
            "xiaomi/mimo-v2.5-pro",
            [{"role": "user", "content": "Hi"}],
            "xiaomi",
            fake_opener,
            reasoning_effort="low",
        )

        self.assertEqual(seen["url"], settings.OPENROUTER_URL)
        self.assertEqual(seen["authorization"], "Bearer secret")
        self.assertEqual(
            seen["payload"],
            {
                "model": "xiaomi/mimo-v2.5-pro",
                "messages": [{"role": "user", "content": "Hi"}],
                "reasoning": {"effort": "low", "exclude": True},
                "temperature": 1,
                "stream": False,
                "response_format": {"type": "json_object"},
                "provider": {
                    "only": ["xiaomi"],
                    "allow_fallbacks": False,
                },
            },
        )

    def test_call_openrouter_sends_opt_in_service_tier_and_waits_longer_for_flex(self) -> None:
        seen = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return b'{"usage": {"prompt_tokens": 1}}'

        def fake_opener(request, timeout: int):
            seen.append((json.loads(request.data.decode("utf-8")), timeout))
            return FakeResponse()

        messages = [{"role": "user", "content": "Hi"}]
        for tier in ("default", "flex", "priority"):
            app.call_openrouter(
                "secret", "openai/gpt-5-mini", messages, "openai", fake_opener, service_tier=tier
            )

        self.assertNotIn("service_tier", seen[0][0])
        self.assertEqual(seen[0][1], openrouter.OPENROUTER_TIMEOUT_SECONDS)
        self.assertEqual(seen[1][0]["service_tier"], "flex")
        self.assertEqual(seen[1][1], openrouter.OPENROUTER_FLEX_TIMEOUT_SECONDS)
        self.assertEqual(seen[2][0]["service_tier"], "priority")
        self.assertEqual(seen[2][1], openrouter.OPENROUTER_TIMEOUT_SECONDS)
        with self.assertRaises(app.AppError):
            app.call_openrouter("secret", "openai/gpt-5-mini", messages, fake_opener, service_tier="turbo")

    def test_save_config_stores_service_tiers_per_workload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            self.assertEqual(app.load_config()["translation_service_tier"], "default")
            saved = app.save_config(
                {"translation_service_tier": "flex", "glossary_service_tier": "priority"}
            )
            loaded = app.load_config()
            with self.assertRaises(app.AppError):
                app.save_config({"translation_service_tier": "turbo"})

        self.assertEqual(saved["translation_service_tier"], "flex")
        self.assertEqual(saved["glossary_service_tier"], "priority")
        self.assertEqual(loaded["translation_service_tier"], "flex")
        self.assertEqual(loaded["glossary_service_tier"], "priority")

    def test_openrouter_providers_list_tier_endpoints_as_tiers_of_their_provider(self) -> None:
        providers = openrouter.providers_from_endpoints(
            [
                {"tag": "openai/flex", "provider_name": "OpenAI", "service_tier": "flex"},
                {"tag": "google-vertex/global", "provider_name": "Google", "service_tier": None},
                {"tag": "azure", "provider_name": "Azure"},
                {"tag": "openai", "provider_name": "OpenAI", "service_tier": None},
                {"tag": "openai/fast", "provider_name": "OpenAI", "service_tier": "priority"},
                {"tag": "openai/ultrafast", "provider_name": "OpenAI", "service_tier": "ultrafast"},
                {"tag": "lonely/flex", "provider_name": "Lonely", "service_tier": "flex"},
            ]
        )

        self.assertEqual(
            providers,
            [
                # A region suffix is a provider of its own, not a tier.
                {"provider": "google-vertex/global", "name": "Google", "service_tiers": []},
                {"provider": "azure", "name": "Azure", "service_tiers": []},
                {"provider": "openai", "name": "OpenAI", "service_tiers": ["flex", "priority"]},
            ],
        )

    def test_call_openrouter_pins_custom_model_provider(self) -> None:
        seen = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return b'{"usage": {"prompt_tokens": 1, "cost": 0.01}}'

        def fake_opener(request, timeout: int):
            seen["payload"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        app.call_openrouter(
            "secret",
            "anthropic/claude-sonnet-4.5",
            [{"role": "user", "content": "Hi"}],
            "anthropic",
            fake_opener,
        )

        self.assertEqual(seen["payload"]["model"], "anthropic/claude-sonnet-4.5")
        self.assertEqual(
            seen["payload"]["provider"],
            {"only": ["anthropic"], "allow_fallbacks": False},
        )

    def test_call_openrouter_retries_without_json_object_and_remembers_model_provider(self) -> None:
        payloads = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return b'{"usage": {"prompt_tokens": 1, "cost": 0.01}}'

        class FakeErrorBody:
            def __init__(self, body: bytes):
                self.body = body

            def read(self) -> bytes:
                return self.body

            def close(self) -> None:
                return None

        def fake_opener(request, timeout: int):
            payload = json.loads(request.data.decode("utf-8"))
            payloads.append(payload)
            if len(payloads) == 1:
                raise HTTPError(
                    request.full_url,
                    400,
                    "Bad Request",
                    {},
                    FakeErrorBody(b'{"error":{"message":"Model does not support json_object response_format."}}'),
                )
            return FakeResponse()

        app.call_openrouter(
            "secret",
            "test/json-object-memory",
            [{"role": "user", "content": "Hi"}],
            "test-provider",
            fake_opener,
        )
        app.call_openrouter(
            "secret",
            "test/json-object-memory",
            [{"role": "user", "content": "Hi"}],
            "test-provider",
            fake_opener,
        )

        self.assertEqual(payloads[0]["response_format"], {"type": "json_object"})
        self.assertNotIn("response_format", payloads[1])
        self.assertNotIn("response_format", payloads[2])
        self.assertEqual(payloads[2]["provider"], {"only": ["test-provider"], "allow_fallbacks": False})

    def test_call_openrouter_falls_back_from_non_strict_schema_to_json_object_to_none(self) -> None:
        payloads = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return b'{"choices":[{"message":{"content":"{}"}}]}'

        class FakeErrorBody:
            def __init__(self, body: bytes):
                self.body = body

            def read(self) -> bytes:
                return self.body

            def close(self) -> None:
                return None

        def fake_opener(request, timeout: int):
            payload = json.loads(request.data.decode("utf-8"))
            payloads.append(payload)
            response_type = payload.get("response_format", {}).get("type")
            if response_type == "json_schema":
                raise HTTPError(
                    request.full_url,
                    400,
                    "Bad Request",
                    {},
                    FakeErrorBody(b'{"error":{"message":"This response format is unavailable"}}'),
                )
            if response_type == "json_object":
                raise HTTPError(
                    request.full_url,
                    400,
                    "Bad Request",
                    {},
                    FakeErrorBody(b'{"error":{"message":"This response_format type is unavailable"}}'),
                )
            return FakeResponse()

        schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        }
        app.call_openrouter(
            "secret",
            "test/schema-fallback-memory",
            [{"role": "user", "content": "Hi"}],
            "test-provider",
            fake_opener,
            schema,
        )
        app.call_openrouter(
            "secret",
            "test/schema-fallback-memory",
            [{"role": "user", "content": "Hi"}],
            "test-provider",
            fake_opener,
            schema,
        )

        schema_format = payloads[0]["response_format"]
        self.assertEqual(schema_format["type"], "json_schema")
        self.assertFalse(schema_format["json_schema"]["strict"])
        self.assertEqual(schema_format["json_schema"]["schema"], schema)
        self.assertEqual(payloads[1]["response_format"], {"type": "json_object"})
        self.assertNotIn("response_format", payloads[2])
        self.assertNotIn("response_format", payloads[3])

    def test_openrouter_model_providers_returns_endpoint_providers(self) -> None:
        seen = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "data": {
                            "endpoints": [
                                {"tag": "anthropic", "provider_name": "Anthropic"},
                                {"tag": "anthropic", "provider_name": "Anthropic duplicate"},
                                {"tag": "google-vertex", "provider_name": "Google Vertex"},
                            ]
                        }
                    }
                ).encode("utf-8")

        def fake_opener(request, timeout: int):
            seen["url"] = request.full_url
            seen["authorization"] = request.headers["Authorization"]
            return FakeResponse()

        providers = app.openrouter_model_providers(
            "anthropic/claude-sonnet-4.5", "secret", fake_opener
        )

        self.assertEqual(
            seen["url"],
            "https://openrouter.ai/api/v1/models/anthropic/claude-sonnet-4.5/endpoints",
        )
        self.assertEqual(seen["authorization"], "Bearer secret")
        self.assertEqual(
            providers,
            [
                {"provider": "anthropic", "name": "Anthropic", "service_tiers": []},
                {"provider": "google-vertex", "name": "Google Vertex", "service_tiers": []},
            ],
        )

    def test_save_config_accepts_openrouter_model_choices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            saved = app.save_config(
                {
                    "openrouter_api_key": "secret",
                    "translation_model": "xiaomi/mimo-v2.5",
                    "translation_provider": "xiaomi",
                    "glossary_model": "xiaomi/mimo-v2.5-pro",
                    "glossary_provider": "xiaomi",
                    "added_models": [
                        {"model": "xiaomi/mimo-v2.5", "provider": "xiaomi"},
                        {"model": "xiaomi/mimo-v2.5-pro", "provider": "xiaomi"},
                    ],
                    "translation_reasoning_effort": "high",
                    "glossary_reasoning_effort": "medium",
                    "glossary_strategy": "rolling",
                }
            )

        self.assertEqual(saved["openrouter_api_key"], "secret")
        self.assertEqual(saved["translation_model"], "xiaomi/mimo-v2.5")
        self.assertEqual(saved["translation_provider"], "xiaomi")
        self.assertEqual(saved["glossary_model"], "xiaomi/mimo-v2.5-pro")
        self.assertEqual(saved["glossary_provider"], "xiaomi")
        self.assertEqual(saved["translation_reasoning_effort"], "high")
        self.assertEqual(saved["glossary_reasoning_effort"], "medium")
        self.assertEqual(saved["glossary_strategy"], "rolling")

    def test_save_config_accepts_custom_models_providers_and_added_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            saved = app.save_config(
                {
                    "openrouter_api_key": "secret",
                    "translation_model": "anthropic/claude-sonnet-4.5",
                    "translation_provider": "anthropic",
                    "glossary_model": "google/gemini-2.5-flash",
                    "glossary_provider": "google-ai-studio",
                    "added_models": [
                        {"model": "anthropic/claude-sonnet-4.5", "provider": "anthropic"},
                        {"model": "anthropic/claude-sonnet-4.5", "provider": "anthropic"},
                        {"model": "google/gemini-2.5-flash", "provider": "google-ai-studio"},
                        {"model": "", "provider": "missing"},
                    ],
                }
            )
            loaded = app.load_config()

        self.assertEqual(saved["translation_model"], "anthropic/claude-sonnet-4.5")
        self.assertEqual(saved["translation_provider"], "anthropic")
        self.assertEqual(saved["glossary_model"], "google/gemini-2.5-flash")
        self.assertEqual(saved["glossary_provider"], "google-ai-studio")
        self.assertEqual(
            loaded["added_models"],
            [
                {"model": "anthropic/claude-sonnet-4.5", "provider": "anthropic"},
                {"model": "google/gemini-2.5-flash", "provider": "google-ai-studio"},
            ],
        )

    def test_load_config_migrates_legacy_saved_models_to_added_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            (Path(tmp) / "translator_config.json").write_text(
                json.dumps(
                    {
                        "translation_model": "deepseek-v4-flash",
                        "translation_provider": "deepseek",
                        "glossary_model": "deepseek-v4-flash",
                        "glossary_provider": "deepseek",
                        "favorite_models": [
                            {"model": "tencent/hy3:free", "provider": "novita"}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            loaded = app.load_config()

        self.assertEqual(loaded["added_models"], [{"model": "tencent/hy3:free", "provider": "novita"}])

    def test_save_config_deselects_model_without_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            saved = app.save_config(
                {
                    "openrouter_api_key": "secret",
                    "translation_model": "anthropic/claude-sonnet-4.5",
                    "translation_provider": "",
                    "added_models": [{"model": "anthropic/claude-sonnet-4.5", "provider": ""}],
                }
            )

        self.assertEqual((saved["translation_model"], saved["translation_provider"]), ("", ""))

    def test_models_not_in_added_models_are_not_selected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            # A config saved before the rule, selecting a model it never added.
            settings.CONFIG_PATH.write_text(
                json.dumps(
                    {
                        "translation_model": "deepseek/deepseek-v4-flash",
                        "translation_provider": "deepseek",
                        "glossary_model": "openai/gpt-5-mini",
                        "glossary_provider": "openai",
                        "added_models": [{"model": "openai/gpt-5-mini", "provider": "openai"}],
                    }
                ),
                encoding="utf-8",
            )
            loaded = app.load_config()
            self.assertEqual((loaded["translation_model"], loaded["translation_provider"]), ("", ""))
            self.assertEqual(loaded["glossary_model"], "openai/gpt-5-mini")

            # Removing the selected model from the list deselects it.
            saved = app.save_config({"added_models": []})

        self.assertEqual((saved["glossary_model"], saved["glossary_provider"]), ("", ""))

    def test_load_config_migrates_legacy_api_key_to_openrouter_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            settings.CONFIG_PATH.write_text(
                json.dumps({"api_key": "legacy-secret"}), encoding="utf-8"
            )
            loaded = app.load_config()

        self.assertEqual(loaded["openrouter_api_key"], "legacy-secret")

    def test_save_config_preserves_openrouter_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            app.save_config(
                {
                    "openrouter_api_key": "openrouter-secret",
                    "translation_model": "deepseek-v4-flash",
                    "glossary_model": "deepseek-v4-flash",
                    "added_models": settings.LEGACY_MODEL_PRESETS,
                }
            )
            saved = app.save_config(
                {
                    "keep_existing_openrouter_key": True,
                    "translation_model": "deepseek-v4-pro",
                    "glossary_model": "mimo-v2.5",
                }
            )

        self.assertEqual(saved["openrouter_api_key"], "openrouter-secret")
        self.assertEqual(saved["translation_model"], "deepseek/deepseek-v4-pro")
        self.assertEqual(saved["glossary_model"], "xiaomi/mimo-v2.5")

    def test_save_config_preserves_omitted_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, "CONFIG_PATH", Path(tmp) / "translator_config.json"
        ):
            app.save_config(
                {
                    "openrouter_api_key": "openrouter-secret",
                    "translation_model": "deepseek-v4-flash",
                    "glossary_model": "deepseek-v4-flash",
                    "added_models": settings.LEGACY_MODEL_PRESETS,
                }
            )
            saved = app.save_config(
                {
                    "translation_model": "mimo-v2.5-pro",
                    "glossary_model": "deepseek-v4-pro",
                }
            )

        self.assertEqual(saved["openrouter_api_key"], "openrouter-secret")
        self.assertEqual(saved["translation_model"], "xiaomi/mimo-v2.5-pro")

    def test_parse_translation_response_rejects_untranslated_chinese(self) -> None:
        payload = {
            "translated_title": "Chapter 1",
            "translated_body": "太玄界 remains untranslated.",
        }

        with self.assertRaises(app.AppError):
            app.parse_translation_response(payload)

    def test_parse_translation_response_rejects_untranslated_korean(self) -> None:
        payload = {
            "translated_title": "Chapter 1",
            "translated_body": "그는 문을 opened.",
        }

        with self.assertRaises(app.AppError):
            app.parse_translation_response(payload)

    def test_source_language_fragments_include_chinese_and_korean(self) -> None:
        self.assertEqual(
            app.source_language_fragments("Outside 通行 and 안녕하세요 again 通行."),
            ["通行", "안녕하세요"],
        )

    def test_merge_glossary_preserves_existing_and_ai_chosen_categories(self) -> None:
        existing = [
            {
                "source_term": "徐邢",
                "english_term": "Xu Xing",
                "category": "character",
                "gender_or_pronoun": "male",
            }
        ]
        updates = [
            {
                "source_term": "徐邢",
                "english_term": "Xu Heng",
                "category": "character",
                "gender_or_pronoun": "unknown",
            },
            {
                "source_term": "太玄界",
                "english_term": "Taixuan Realm",
                "category": "place",
                "gender_or_pronoun": "",
            },
            {
                "source_term": "今天",
                "english_term": "today",
                "category": "ordinary_vocabulary",
            },
        ]

        merged = app.merge_glossary_entries(existing, updates)

        self.assertEqual(merged[0]["english_term"], "Xu Xing")
        self.assertNotIn("notes", merged[0])
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[1]["source_term"], "太玄界")
        self.assertEqual(merged[2]["category"], "ordinary_vocabulary")

    def test_populate_glossary_can_defer_existing_entry_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text(
                json.dumps(
                    [
                        {
                            "source_term": "徐邢",
                            "english_term": "Xu Xing",
                            "category": "character",
                            "gender_or_pronoun": "",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            pending: list[dict[str, str]] = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                self.assertEqual(model, "deepseek/deepseek-v4-pro")
                return {
                    "glossary_updates": [
                        {
                            "source_term": "徐邢",
                            "english_term": "Xu Xing",
                            "category": "character",
                            "gender_or_pronoun": "male",
                        },
                        {
                            "source_term": "太玄界",
                            "english_term": "Taixuan Realm",
                            "category": "place",
                            "gender_or_pronoun": "",
                        },
                    ]
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                result = app.populate_glossary_for_chapter(
                    "Book",
                    "001_第1章.txt",
                    fake_call,
                    defer_existing_updates=True,
                    deferred_existing_updates=pending,
                )

            self.assertEqual([entry["source_term"] for entry in result], ["徐邢", "太玄界"])
            self.assertEqual(result[0]["gender_or_pronoun"], "")
            self.assertEqual(result[1]["english_term"], "Taixuan Realm")
            self.assertEqual([entry["source_term"] for entry in pending], ["徐邢"])
            self.assertEqual(
                json.loads(glossary.read_text(encoding="utf-8")),
                [
                    {
                        "source_term": "徐邢",
                        "english_term": "Xu Xing",
                        "category": "character",
                        "gender_or_pronoun": "",
                    },
                    {
                        "source_term": "太玄界",
                        "english_term": "Taixuan Realm",
                        "category": "place",
                        "gender_or_pronoun": "",
                    },
                ],
            )

    def test_glossary_prompt_only_appends_to_system_prompt_as_glossary_grows(self) -> None:
        def entries(count: int) -> list[dict[str, str]]:
            return [
                {"source_term": f"词{i}", "english_term": f"Term {i}", "category": "term", "gender_or_pronoun": ""}
                for i in range(count)
            ]

        first_system, first_user = app.build_glossary_messages("第1章", "正文", entries(53))
        second_system, second_user = app.build_glossary_messages("第2章", "正文二", entries(59))

        # The prompt cache reuses the longest unchanged prefix, so the earlier
        # system prompt must stay the start of the later one.
        self.assertTrue(second_system["content"].startswith(first_system["content"]))
        self.assertIn("Term 52", first_system["content"])
        self.assertIn("Term 58", second_system["content"])
        self.assertNotIn("Term", first_user["content"])
        self.assertNotIn("Term", second_user["content"])

    def test_glossary_prompt_does_not_hardcode_category_options(self) -> None:
        messages = app.build_glossary_messages("第1章", "正文", [])
        user_prompt = messages[1]["content"]

        self.assertIn("AI-chosen concise category label", user_prompt)
        self.assertNotIn("character|place|sect", user_prompt)

    def test_glossary_category_ui_is_free_text(self) -> None:
        app_source = frontend_source()

        self.assertIn("entry.category", app_source)
        self.assertNotIn("categories.map", app_source)
        self.assertNotIn("proper_noun", app_source)

    def test_glossary_page_is_rendered(self) -> None:
        app_source = frontend_source()

        self.assertIn("GlossaryPage", app_source)
        self.assertIn("Save Glossary", app_source)
        self.assertIn("Add Entry", app_source)

    def test_loading_a_book_clears_stale_chapters_before_requesting_new_ones(self) -> None:
        app_source = (
            Path(__file__).resolve().parents[1] / "frontend" / "src" / "state" / "book.tsx"
        ).read_text(encoding="utf-8")
        load_start = app_source.index("const loadChapters")
        request_start = app_source.index("await api.chapters(nextNovel)", load_start)
        loading_setup = app_source[load_start:request_start]

        self.assertIn("setChapters([]);", loading_setup)

    def test_epub_export_ui_is_rendered(self) -> None:
        app_source = frontend_source()
        api_source = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "api.ts").read_text(
            encoding="utf-8"
        )

        self.assertIn("Export EPUB", app_source)
        self.assertIn("disabled={!canExport || exportProgress !== null}", app_source)
        self.assertNotIn("disabled={!canExport || busy}", app_source)
        self.assertIn("exportEpub", app_source)
        self.assertIn("exportEpubUrl", api_source)
        self.assertIn("/api/export/epub", api_source)

    def test_scraper_is_connected_to_api_and_ui(self) -> None:
        root = Path(__file__).resolve().parents[1]
        app_source = frontend_source()
        api_source = (root / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
        server_source = (root / "novel_translator" / "server.py").read_text(encoding="utf-8")

        self.assertIn("Source URL", app_source)
        self.assertIn("Change source", app_source)
        self.assertIn("api.setNovelSource", app_source)
        self.assertIn("/api/novel/source", api_source)
        self.assertIn('parsed.path == "/api/novel/source"', server_source)
        self.assertIn("scrapeState", app_source)
        self.assertIn("api.scrape", app_source)
        self.assertIn("api.scrapeState", app_source)
        self.assertIn("/api/scrape", api_source)
        self.assertIn("handle_scrape", server_source)
        self.assertIn("download_69shuba_range", server_source)
        self.assertIn("download_bookto_range", server_source)
        self.assertIn("download_uukanshu_range", server_source)

    def test_bulk_translation_progress_ui_is_rendered(self) -> None:
        app_source = frontend_source()
        api_source = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "api.ts").read_text(
            encoding="utf-8"
        )
        server_source = (Path(__file__).resolve().parents[1] / "novel_translator" / "server.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("runTranslate", app_source)
        self.assertIn("Translate + Glossary", app_source)
        self.assertIn("BulkBadge", app_source)
        self.assertIn("api.startBulkTranslation(novel, queue)", app_source)
        self.assertIn("api.bulkTranslation(nextNovel)", app_source)
        self.assertIn("/api/bulk-translate", api_source)
        self.assertIn("/api/bulk-translate", server_source)

    def test_settings_page_owns_key_and_models(self) -> None:
        root = Path(__file__).resolve().parents[1]
        app_source = frontend_source()
        reader_source = (root / "frontend" / "src" / "pages" / "ReaderPage.tsx").read_text(
            encoding="utf-8"
        )
        glossary_source = (root / "frontend" / "src" / "pages" / "GlossaryPage.tsx").read_text(
            encoding="utf-8"
        )

        self.assertIn('path="settings"', app_source)
        self.assertIn("SettingsPage", app_source)
        self.assertIn("openrouter_api_key", app_source)
        self.assertNotIn("nvidia_api_key", app_source)
        self.assertIn("translation_provider", app_source)
        self.assertIn("glossary_provider", app_source)
        self.assertIn("added_models", app_source)
        self.assertNotIn("ModelSelect", reader_source)
        self.assertNotIn("OpenRouter API key", glossary_source)

    def test_single_translation_uses_persisted_queue_and_progress_status(self) -> None:
        app_source = frontend_source()

        self.assertIn('onTranslate("full")', app_source)
        self.assertIn('onTranslate("only")', app_source)
        self.assertIn("useBulkTranslation", app_source)
        self.assertIn("Translating ${current}/${state.items.length} chapters", app_source)

    def test_bulk_translation_state_persists_to_disk(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = []

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                defer_existing_glossary_updates: bool = False,
                deferred_existing_glossary_updates=None,
                **kwargs,
            ) -> dict[str, str]:
                seen.append(
                    (
                        novel,
                        filename,
                        populate_glossary,
                        defer_existing_glossary_updates,
                        deferred_existing_glossary_updates is not None,
                    )
                )
                return {"filename": filename}

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ), patch.object(
                bulk_translate, "load_config", return_value={"glossary_strategy": "full"}
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [
                        {"filename": "001.txt", "title": "Chapter 1", "status": "pending"},
                        {"filename": "002.txt", "title": "Chapter 2", "status": "pending"},
                    ],
                )

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

            self.assertFalse(state["running"])
            self.assertEqual(
                seen,
                [
                    ("Book One", "001.txt", True, True, True),
                    ("Book One", "002.txt", True, True, True),
                ],
            )
            self.assertEqual([item["status"] for item in state["items"]], ["done", "done"])
            self.assertEqual(
                json.loads((root / "data" / "bulk" / "Book One.json").read_text(encoding="utf-8"))["items"][0]["message"],
                "Saved",
            )

    def test_bulk_translations_for_different_books_run_in_parallel(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started_novels: set[str] = set()
            started_lock = threading.Lock()
            both_started = threading.Event()
            release_translations = threading.Event()

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                **kwargs,
            ) -> dict[str, str]:
                with started_lock:
                    started_novels.add(novel)
                    if len(started_novels) == 2:
                        both_started.set()
                if not release_translations.wait(2):
                    raise AssertionError("Concurrent translation worker did not start.")
                return {"filename": filename}

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ), patch.object(
                bulk_translate, "load_config", return_value={"glossary_strategy": "full"}
            ):
                try:
                    for novel in ("Book One", "Book Two"):
                        bulk_translate.start_bulk_translation(
                            novel,
                            [
                                {
                                    "filename": "001.txt",
                                    "title": "Chapter 1",
                                    "status": "pending",
                                }
                            ],
                        )

                    self.assertTrue(
                        both_started.wait(2),
                        "Both books did not translate concurrently.",
                    )
                    for novel in ("Book One", "Book Two"):
                        state = bulk_translate.get_bulk_state(novel)
                        self.assertTrue(state["running"])
                        self.assertEqual(state["novel"], novel)
                        self.assertEqual(state["items"][0]["status"], "translating")
                finally:
                    release_translations.set()

                deadline = time.time() + 2
                states = {
                    novel: bulk_translate.get_bulk_state(novel)
                    for novel in ("Book One", "Book Two")
                }
                while any(state["running"] for state in states.values()) and time.time() < deadline:
                    time.sleep(0.02)
                    states = {
                        novel: bulk_translate.get_bulk_state(novel)
                        for novel in ("Book One", "Book Two")
                    }

            self.assertEqual(started_novels, {"Book One", "Book Two"})
            for novel, state in states.items():
                self.assertFalse(state["running"])
                self.assertFalse(state["aborted"])
                self.assertEqual(state["novel"], novel)
                self.assertEqual(state["items"][0]["status"], "done")
                self.assertEqual(state["items"][0]["message"], "Saved")

    def test_failed_bulk_translation_does_not_resume(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = []

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                defer_existing_glossary_updates: bool = False,
                deferred_existing_glossary_updates=None,
                **kwargs,
            ) -> dict[str, str]:
                seen.append(
                    (
                        novel,
                        filename,
                        populate_glossary,
                        defer_existing_glossary_updates,
                        deferred_existing_glossary_updates is not None,
                    )
                )
                raise app.AppError("Model message was not valid glossary JSON.", 502)

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ), patch.object(
                bulk_translate, "load_config", return_value={"glossary_strategy": "full"}
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [
                        {"filename": "001.txt", "title": "Chapter 1", "status": "pending"},
                        {"filename": "002.txt", "title": "Chapter 2", "status": "pending"},
                    ],
                )

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

                self.assertFalse(state["running"])
                self.assertTrue(state["aborted"])
                self.assertEqual(seen, [("Book One", "001.txt", True, True, True)])
                self.assertEqual([item["status"] for item in state["items"]], ["failed", "pending"])

                bulk_translate.get_bulk_state("Book One")
                time.sleep(0.1)

            self.assertEqual(seen, [("Book One", "001.txt", True, True, True)])

    def test_bulk_translation_flushes_deferred_glossary_updates_at_end(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book One" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            glossary = glossaries / "Book One" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            glossary.write_text(
                json.dumps(
                    [
                        {
                            "source_term": "徐邢",
                            "english_term": "Xu Xing",
                            "category": "character",
                            "gender_or_pronoun": "",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            seen = []

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                defer_existing_glossary_updates: bool = False,
                deferred_existing_glossary_updates=None,
                **kwargs,
            ) -> dict[str, str]:
                seen.append(
                    (
                        novel,
                        filename,
                        populate_glossary,
                        defer_existing_glossary_updates,
                        deferred_existing_glossary_updates is not None,
                    )
                )
                self.assertTrue(defer_existing_glossary_updates)
                self.assertIsNotNone(deferred_existing_glossary_updates)
                deferred_existing_glossary_updates.append(
                    {
                        "source_term": "徐邢",
                        "english_term": "Xu Xing",
                        "category": "character",
                        "gender_or_pronoun": "male",
                    }
                )
                app.save_glossary(
                    [
                        *app.load_glossary(novel),
                        {
                            "source_term": "太玄界",
                            "english_term": "Taixuan Realm",
                            "category": "place",
                            "gender_or_pronoun": "",
                        },
                    ],
                    novel,
                )
                return {"filename": filename}

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                settings, "OUTPUT_ROOT", output
            ), patch.object(settings, "TRANSLATED_ROOT", translated), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [{"filename": "001.txt", "title": "Chapter 1", "status": "pending"}],
                )

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

            self.assertFalse(state["running"])
            self.assertEqual(seen, [("Book One", "001.txt", True, True, True)])
            deadline = time.time() + 2
            while time.time() < deadline:
                current_glossary = json.loads(glossary.read_text(encoding="utf-8"))
                if current_glossary[0]["gender_or_pronoun"] == "male":
                    break
                time.sleep(0.02)
            self.assertEqual(
                json.loads(glossary.read_text(encoding="utf-8")),
                [
                    {
                        "source_term": "徐邢",
                        "english_term": "Xu Xing",
                        "category": "character",
                        "gender_or_pronoun": "male",
                    },
                    {
                        "source_term": "太玄界",
                        "english_term": "Taixuan Realm",
                        "category": "place",
                        "gender_or_pronoun": "",
                    },
                ],
            )

    def test_failed_bulk_translation_still_flushes_deferred_glossary_updates(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book One" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            glossary = glossaries / "Book One" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            glossary.write_text(
                json.dumps(
                    [
                        {
                            "source_term": "徐邢",
                            "english_term": "Xu Xing",
                            "category": "character",
                            "gender_or_pronoun": "",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                defer_existing_glossary_updates: bool = False,
                deferred_existing_glossary_updates=None,
                **kwargs,
            ) -> dict[str, str]:
                self.assertTrue(defer_existing_glossary_updates)
                self.assertIsNotNone(deferred_existing_glossary_updates)
                deferred_existing_glossary_updates.append(
                    {
                        "source_term": "徐邢",
                        "english_term": "Xu Xing",
                        "category": "character",
                        "gender_or_pronoun": "male",
                    }
                )
                raise app.AppError("Model message was not valid glossary JSON.", 502)

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                settings, "OUTPUT_ROOT", output
            ), patch.object(settings, "TRANSLATED_ROOT", translated), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [{"filename": "001.txt", "title": "Chapter 1", "status": "pending"}],
                )

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

            self.assertFalse(state["running"])
            self.assertTrue(state["aborted"])
            self.assertEqual(
                json.loads(glossary.read_text(encoding="utf-8")),
                [
                    {
                        "source_term": "徐邢",
                        "english_term": "Xu Xing",
                        "category": "character",
                        "gender_or_pronoun": "male",
                    }
                ],
            )

    def test_aborted_bulk_translation_stops_and_does_not_resume(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = []

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                defer_existing_glossary_updates: bool = False,
                deferred_existing_glossary_updates=None,
                **kwargs,
            ) -> dict[str, str]:
                seen.append(
                    (
                        novel,
                        filename,
                        populate_glossary,
                        defer_existing_glossary_updates,
                        deferred_existing_glossary_updates is not None,
                    )
                )
                raise app.AppError("Bulk translation aborted.", 409)

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ), patch.object(
                bulk_translate, "load_config", return_value={"glossary_strategy": "full"}
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [
                        {"filename": "001.txt", "title": "Chapter 1", "status": "pending"},
                        {"filename": "002.txt", "title": "Chapter 2", "status": "pending"},
                    ],
                )

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

                self.assertFalse(state["running"])
                self.assertTrue(state["aborted"])
                self.assertEqual(seen, [("Book One", "001.txt", True, True, True)])
                self.assertEqual([item["status"] for item in state["items"]], ["aborted", "pending"])

                bulk_translate.get_bulk_state("Book One")
                time.sleep(0.1)

            self.assertEqual(seen, [("Book One", "001.txt", True, True, True)])

    def test_new_bulk_translation_can_start_while_aborted_worker_unwinds(self) -> None:
        from novel_translator import bulk_translate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first_started = threading.Event()
            release_first = threading.Event()

            def fake_translate(
                novel: str,
                filename: str,
                populate_glossary: bool = True,
                should_abort=None,
                **kwargs,
            ) -> dict[str, str]:
                if filename == "001.txt":
                    first_started.set()
                    self.assertTrue(release_first.wait(2))
                    self.assertTrue(should_abort())
                    raise app.AppError("Bulk translation aborted.", 409)
                return {"filename": filename}

            with patch.object(settings, "DATA_ROOT", root / "data"), patch.object(
                bulk_translate, "translate_chapter", fake_translate
            ), patch.object(
                bulk_translate, "load_config", return_value={"glossary_strategy": "full"}
            ):
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [{"filename": "001.txt", "title": "Chapter 1", "status": "pending"}],
                )
                self.assertTrue(first_started.wait(2))

                aborted = bulk_translate.abort_bulk_translation("Book One")
                self.assertFalse(aborted["running"])
                bulk_translate.start_bulk_translation(
                    "Book One",
                    [{"filename": "002.txt", "title": "Chapter 2", "status": "pending"}],
                )
                release_first.set()

                deadline = time.time() + 2
                state = bulk_translate.get_bulk_state("Book One")
                while state["running"] and time.time() < deadline:
                    time.sleep(0.02)
                    state = bulk_translate.get_bulk_state("Book One")

                self.assertFalse(state["running"])
                self.assertFalse(state["aborted"])
                self.assertEqual([item["filename"] for item in state["items"]], ["002.txt"])
                self.assertEqual([item["status"] for item in state["items"]], ["done"])

    def test_novel_glossary_does_not_fall_back_to_global_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            global_glossary = root / "glossary.json"
            glossaries = root / "glossaries"
            global_glossary.write_text(
                json.dumps(
                    [
                        {
                            "source_term": "太玄界",
                            "english_term": "Taixuan Realm",
                            "category": "place",
                            "gender_or_pronoun": "",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            with patch.object(settings, "GLOSSARY_PATH", global_glossary), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                self.assertEqual(app.load_glossary("Book"), [])
                app.save_glossary(
                    [
                        {
                            "source_term": "徐邢",
                            "english_term": "Xu Xing",
                            "category": "character",
                            "gender_or_pronoun": "male",
                        }
                    ],
                    "Book",
                )
                self.assertEqual(app.load_glossary("Book")[0]["source_term"], "徐邢")
                self.assertTrue((glossaries / "Book" / "glossary" / "glossary.json").exists())

    def test_write_json_replaces_file_without_leaving_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "glossary.json"
            path.write_text(json.dumps([{"source_term": "old"}]), encoding="utf-8")

            app.write_json(path, [{"source_term": "太玄界", "english_term": "Taixuan Realm"}])

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                [{"source_term": "太玄界", "english_term": "Taixuan Realm"}],
            )
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_translate_chapter_writes_output_and_updates_glossary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossaries.mkdir()
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                self.assertEqual(api_key, "secret")
                calls.append(model)
                if model == "deepseek/deepseek-v4-pro":
                    return {
                        "glossary_updates": [
                            {
                                "source_term": "太玄界",
                                "english_term": "Taixuan Realm",
                                "category": "place",
                                "gender_or_pronoun": "",
                            }
                        ]
                    }
                self.assertEqual(model, "deepseek/deepseek-v4-flash")
                return {
                    "translated_title": "Chapter 1",
                    "translated_body": "The Taixuan Realm.",
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                result = app.translate_chapter("Book", "001_第1章.txt", fake_call)

            written = translated / "Book" / "translated" / "001_第1章.txt"
            self.assertTrue(written.exists())
            self.assertIn("The Taixuan Realm.", written.read_text(encoding="utf-8"))
            self.assertEqual(result["glossary"][0]["source_term"], "太玄界")
            self.assertEqual(len(json.loads(glossary.read_text(encoding="utf-8"))), 1)
            self.assertEqual(calls, ["deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-flash"])

    def test_translate_only_skips_glossary_population(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text(
                json.dumps(
                    [
                        {
                            "source_term": "太玄界",
                            "english_term": "Taixuan Realm",
                            "category": "place",
                            "gender_or_pronoun": "",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(model)
                self.assertIn("Taixuan Realm", messages[0]["content"])
                return {
                    "translated_title": "Chapter 1",
                    "translated_body": "The Taixuan Realm.",
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(calls, ["deepseek/deepseek-v4-flash"])

    def test_translate_only_retries_invalid_translation_json_by_continuing_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            failure_log = root / "llm_failures.jsonl"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(json.dumps(messages, ensure_ascii=False))
                if len(calls) < 3:
                    return {"choices": [{"message": {"content": "not json"}}]}
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "translated_title": "Chapter 1",
                                        "translated_body": "The Taixuan Realm.",
                                    }
                                )
                            }
                        }
                    ]
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(
                settings, "LLM_FAILURE_LOG", failure_log
            ):
                result = app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 3)
            first_messages = json.loads(calls[0])
            second_messages = json.loads(calls[1])
            third_messages = json.loads(calls[2])
            self.assertEqual(second_messages[:2], first_messages)
            self.assertEqual(second_messages[2], {"role": "assistant", "content": "not json"})
            self.assertIn("not valid JSON", second_messages[3]["content"])
            self.assertEqual(third_messages[:4], second_messages)
            self.assertEqual(third_messages[4], {"role": "assistant", "content": "not json"})
            self.assertIn("resend the corrected translation", third_messages[5]["content"])
            self.assertIn("The Taixuan Realm.", result["translated"])
            log_entries = [json.loads(line) for line in failure_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(log_entries), 2)
            self.assertEqual(log_entries[0]["event"], "translation_parse_error")
            self.assertEqual(log_entries[1]["request"]["messages"][:2], log_entries[0]["request"]["messages"])
            self.assertEqual(log_entries[1]["request"]["messages"][2], {"role": "assistant", "content": "not json"})
            self.assertEqual(
                log_entries[0]["response"]["choices"][0]["message"]["content"],
                "not json",
            )

    def test_populate_glossary_retries_invalid_json_by_continuing_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            failure_log = root / "llm_failures.jsonl"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(json.dumps(messages, ensure_ascii=False))
                if len(calls) < 3:
                    return {"choices": [{"message": {"content": "not json"}}]}
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "glossary_updates": [
                                            {
                                                "source_term": "太玄界",
                                                "english_term": "Taixuan Realm",
                                                "category": "place",
                                                "gender_or_pronoun": "",
                                            }
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(
                settings, "LLM_FAILURE_LOG", failure_log
            ):
                result = app.populate_glossary_for_chapter("Book", "001_第1章.txt", fake_call)

            self.assertEqual(len(calls), 3)
            first_messages = json.loads(calls[0])
            second_messages = json.loads(calls[1])
            third_messages = json.loads(calls[2])
            self.assertEqual(second_messages[:2], first_messages)
            self.assertEqual(second_messages[2], {"role": "assistant", "content": "not json"})
            self.assertIn("not valid JSON", second_messages[3]["content"])
            self.assertEqual(third_messages[:4], second_messages)
            self.assertEqual(third_messages[4], {"role": "assistant", "content": "not json"})
            self.assertIn("resend the glossary extraction", third_messages[5]["content"])
            self.assertEqual(result[0]["source_term"], "太玄界")
            log_entries = [json.loads(line) for line in failure_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(log_entries), 2)
            self.assertEqual(log_entries[0]["event"], "glossary_parse_error")
            self.assertEqual(
                log_entries[0]["response"]["choices"][0]["message"]["content"],
                "not json",
            )

    def test_translate_only_retries_http_503_from_both_backends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n太玄界。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(json.dumps(messages, ensure_ascii=False))
                if len(calls) == 1:
                    raise app.AppError(
                        "OpenRouter request failed: HTTP 503 service unavailable", 502
                    )
                if len(calls) == 2:
                    raise app.AppError(
                        "Codex request failed: HTTP 503 service unavailable", 502
                    )
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "translated_title": "Chapter 1",
                                        "translated_body": "The Taixuan Realm.",
                                    }
                                )
                            }
                        }
                    ]
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(translation, "REQUEST_RETRY_DELAY_SECONDS", 0):
                result = app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[1], calls[0])
            self.assertEqual(calls[2], calls[0])
            self.assertIn("The Taixuan Realm.", result["translated"])

    def test_tiny_translation_with_source_language_uses_incomplete_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            long_body = "太玄界。" * 120
            (novel_dir / "001_第1章.txt").write_text(f"第1章\n\n{long_body}", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(messages)
                if len(calls) == 1:
                    return {
                        "translated_title": "Chapter 1",
                        "translated_body": "A streak of 遁光.",
                    }
                self.assertIn("did not provide a complete chapter translation", messages[-1]["content"])
                self.assertIn("translate the entire original chapter again", messages[-1]["content"])
                return {
                    "translated_title": "Chapter 1",
                    "translated_body": "The Taixuan Realm. " * 120,
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                result = app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 2)
            self.assertIn("The Taixuan Realm.", result["translated"])

    def test_translate_only_repairs_remaining_chinese(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n通行區域。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(messages[0]["content"])
                if len(calls) == 1:
                    return {
                        "translated_title": "Chapter 1",
                        "translated_body": "Outside the 通行 area.",
                    }
                self.assertGreaterEqual(len(messages), 4)
                self.assertEqual(messages[2]["role"], "assistant")
                self.assertIn("Outside the 通行 area.", messages[2]["content"])
                self.assertIn("fragments", messages[-1]["content"])
                return {
                    "replacements": [
                        {"source": "通行", "replacement": "permitted passage"}
                    ]
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                result = app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 2)
            self.assertIn("Outside the permitted passage area.", result["translated"])

    def test_translate_only_repairs_remaining_korean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_1.txt").write_text("1\n\n문.", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(messages)
                if len(calls) == 1:
                    return {
                        "translated_title": "Chapter 1",
                        "translated_body": "He opened the 문.",
                    }
                self.assertIn("Chinese or Korean", messages[-1]["content"])
                return {"replacements": [{"source": "문", "replacement": "door"}]}

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ):
                result = app.translate_chapter(
                    "Book", "001_1.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 2)
            self.assertIn("He opened the door.", result["translated"])

    def test_fragment_repair_falls_back_to_full_repair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            translated = root / "translated"
            glossaries = root / "glossaries"
            novel_dir = output / "Book" / "source"
            novel_dir.mkdir(parents=True)
            (novel_dir / "001_第1章.txt").write_text("第1章\n\n遁光。", encoding="utf-8")
            config = root / "translator_config.json"
            global_glossary = root / "glossary.json"
            glossary = glossaries / "Book" / "glossary" / "glossary.json"
            glossary.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "api_key": "secret",
                        "translation_model": "deepseek-v4-flash",
                        "glossary_model": "deepseek-v4-pro",
                        "added_models": DEEPSEEK_ADDED_MODELS,
                    }
                ),
                encoding="utf-8",
            )
            glossary.write_text("[]", encoding="utf-8")
            calls = []

            def fake_call(api_key: str, model: str, messages: list[dict[str, str]]) -> dict:
                calls.append(messages[0]["content"])
                if len(calls) == 1:
                    return {
                        "translated_title": "Chapter 1",
                        "translated_body": "A streak of 遁光.",
                    }
                if len(calls) == 2:
                    self.assertGreaterEqual(len(messages), 4)
                    self.assertEqual(messages[2]["role"], "assistant")
                    return {"replacements": [{"source": "遁光", "replacement": "遁 light"}]}
                self.assertIn("repair English novel translation JSON", messages[0]["content"])
                return {
                    "translated_title": "Chapter 1",
                    "translated_body": "A streak of escape light.",
                }

            with patch.object(settings, "OUTPUT_ROOT", output), patch.object(
                settings, "TRANSLATED_ROOT", translated
            ), patch.object(settings, "CONFIG_PATH", config), patch.object(
                settings, "GLOSSARY_PATH", global_glossary
            ), patch.object(
                settings, "GLOSSARY_ROOT", glossaries
            ), patch.object(translation, "REQUEST_RETRY_DELAY_SECONDS", 0):
                result = app.translate_chapter(
                    "Book", "001_第1章.txt", fake_call, populate_glossary=False
                )

            self.assertEqual(len(calls), 3)
            self.assertIn("escape light", result["translated"])

    def test_second_server_cannot_share_an_existing_port(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "novel_translator.server.settings.DATA_ROOT", Path(temp_dir)
        ):
            first = acquire_server_lock(8765)
            try:
                with self.assertRaises(OSError):
                    acquire_server_lock(8765)
            finally:
                release_server_lock(first)


if __name__ == "__main__":
    unittest.main()
