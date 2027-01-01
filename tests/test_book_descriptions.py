from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_translator import bulk_translate, settings
from novel_translator.chapters import novel_metadata
from novel_translator.novel_names import ensure_translated_description, needs_translated_description
from scraper import download_69shuba, download_qidian, download_twkan, download_uukanshu
from scraper.backfill_descriptions import backfill
from scraper.library import save_description

CONFIG = {
    "openrouter_api_key": "key",
    "translation_backend": "openrouter",
    "translation_model": "model",
    "translation_provider": "provider",
    "translation_reasoning_effort": "none",
    "codex_translation_model": "",
    "codex_fast_mode": False,
}


def write_book(output: Path, name: str, metadata: dict[str, object]) -> Path:
    source = output / name / "source"
    source.mkdir(parents=True)
    (source / "001_第1章.txt").write_text("第1章\n\n正文", encoding="utf-8")
    (output / name / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    return source


def read_metadata(output: Path, name: str) -> dict[str, object]:
    return json.loads((output / name / "metadata.json").read_text(encoding="utf-8"))


class ExtractDescriptionTests(unittest.TestCase):
    def test_twkan_drops_keyword_line(self) -> None:
        html = """
        <meta property="og:description" content="短簡介...">
        <div class="navtxt">
          <p>陸繡穿越到一個遊戲化的世界。</p>
          小說關鍵詞：你做的副本是給人玩的嗎？無彈窗
        </div>
        """
        self.assertEqual(download_twkan.extract_description(html), "陸繡穿越到一個遊戲化的世界。")

    def test_69shuba_keeps_line_breaks_and_drops_keyword_paragraph(self) -> None:
        html = """
        <div class="navtxt">
          <p>你装备了布甲+1.<br />
          你装备了武器普通铁剑+1.<br />
          <br />
          按道理来说，得到这么一个金手指应该吊炸天。</p>
          <p>小说关键词：我可以无限装备无弹窗</p>
        </div>
        """
        self.assertEqual(
            download_69shuba.extract_description(html),
            "你装备了布甲+1.\n你装备了武器普通铁剑+1.\n按道理来说，得到这么一个金手指应该吊炸天。",
        )

    def test_69shuba_markdown_fallback_has_no_description(self) -> None:
        self.assertEqual(download_69shuba.extract_description("Markdown Content:\n# 书名"), "")

    def test_uukanshu_ignores_inline_cover(self) -> None:
        html = """
        <p class="bookintro"><img class="thumbnail" src="cover.jpg" alt="我的分身帝國">    意外擁有了分裂自己的能力。
        </p>
        """
        self.assertEqual(download_uukanshu.extract_description(html), "意外擁有了分裂自己的能力。")

    def test_qidian_falls_back_to_og_description(self) -> None:
        html = """
        <meta name="description" content="卷土创作的科幻小说《领主进化》，您可以在起点中文网在线阅读全部内容">
        <meta property="og:description" content="布满灰尘的破碎屏幕上，闪耀着如下信息。">
        """
        self.assertEqual(download_qidian.extract_description(html), "布满灰尘的破碎屏幕上，闪耀着如下信息。")

    def test_qidian_prefers_full_intro(self) -> None:
        html = """
        <meta property="og:description" content="短">
        <p class="intro-detail" id="book-intro-detail">第一段<br>第二段</p>
        """
        self.assertEqual(download_qidian.extract_description(html), "第一段\n第二段")


class SaveDescriptionTests(unittest.TestCase):
    def test_keeps_existing_description(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            source = write_book(output, "书", {"name": "书"})

            save_description(source, "  第一个简介  ")
            save_description(source, "第二个简介")
            save_description(source, "")

            self.assertEqual(read_metadata(output, "书")["description"], "第一个简介")


class TranslateDescriptionTests(unittest.TestCase):
    def test_translates_with_matching_glossary_terms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            write_book(output, "书", {"name": "书", "translated_name": "Book", "description": "陆景晨走了进来。"})
            glossary_dir = root / "glossary" / "书" / "glossary"
            glossary_dir.mkdir(parents=True)
            (glossary_dir / "glossary.json").write_text(
                json.dumps(
                    [
                        {"source_term": "陆景晨", "english_term": "Lu Jingchen", "category": "character"},
                        {"source_term": "无关", "english_term": "Unrelated", "category": "term"},
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            prompts: list[str] = []

            def fake_api(_key: str, _model: str, messages: list[dict[str, str]]) -> dict[str, object]:
                prompts.append(messages[-1]["content"])
                return {"translated_description": "Lu Jingchen walked in."}

            with (
                patch.object(settings, "GLOSSARY_ROOT", root / "glossary"),
                patch("novel_translator.novel_names.load_config", return_value=CONFIG),
            ):
                self.assertTrue(needs_translated_description("书", output))
                result = ensure_translated_description("书", output, call_api=fake_api)
                self.assertFalse(needs_translated_description("书", output))
                metadata = novel_metadata("书", output, enqueue_name=False)

            self.assertEqual(result, "Lu Jingchen walked in.")
            self.assertIn("陆景晨 => Lu Jingchen", prompts[0])
            self.assertNotIn("Unrelated", prompts[0])
            self.assertEqual(metadata["description"], "陆景晨走了进来。")
            self.assertEqual(metadata["translated_description"], "Lu Jingchen walked in.")

    def test_rejects_untranslated_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            write_book(output, "书", {"name": "书", "description": "简介"})

            with (
                patch.object(settings, "GLOSSARY_ROOT", output / "glossary"),
                patch("novel_translator.novel_names.load_config", return_value=CONFIG),
                self.assertRaises(Exception),
            ):
                ensure_translated_description(
                    "书", output, call_api=lambda *_: {"translated_description": "还是中文"}
                )
            self.assertNotIn("translated_description", read_metadata(output, "书"))


class QueueDescriptionTests(unittest.TestCase):
    def test_opening_a_book_requeues_a_finished_title_job_for_its_synopsis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            write_book(output, "书", {"name": "书", "translated_name": "Book", "description": "简介"})

            with (
                patch.object(settings, "DATA_ROOT", root / "data"),
                patch.object(settings, "OUTPUT_ROOT", output),
                patch("novel_translator.bulk_translate._start_worker"),
            ):
                state = bulk_translate.load_bulk_state("书")
                state["items"] = [
                    {
                        "filename": bulk_translate.NOVEL_NAME_TRANSLATION_FILENAME,
                        "title": "Novel title",
                        "status": "done",
                        "mode": "name",
                        "message": "Done",
                    }
                ]
                bulk_translate.save_bulk_state("书", state)

                # The library only queues titles, so it leaves the synopsis alone.
                listed = bulk_translate.enqueue_novel_name_translation("书")
                self.assertEqual([item["status"] for item in listed["items"]], ["done"])

                opened = bulk_translate.enqueue_novel_name_translation("书", include_description=True)

            self.assertEqual([item["status"] for item in opened["items"]], ["pending"])
            self.assertEqual(opened["items"][0]["mode"], "name")


class BackfillTests(unittest.TestCase):
    def test_fills_missing_descriptions_from_the_first_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            write_book(
                output,
                "有简介",
                {"description": "旧简介", "source_url": "https://twkan.com/book/1.html"},
            )
            write_book(
                output,
                "换过来源",
                {
                    "source_url": "https://twkan.com/book/2.html",
                    "sources": [
                        {"url": "https://www.qidian.com/book/2/"},
                        {"url": "https://twkan.com/book/2.html"},
                    ],
                },
            )
            write_book(output, "不支持", {"source_url": "https://example.com/book/3"})
            fetched: list[str] = []

            def fake_fetch(url: str) -> str:
                fetched.append(url)
                return f"简介 {url}"

            with patch.dict(
                "scraper.backfill_descriptions.FETCHERS",
                {"twkan.com": fake_fetch, "www.qidian.com": fake_fetch},
            ):
                counts = backfill(output, delay=0)

            self.assertEqual(counts, {"saved": 1, "failed": 0, "skipped": 1})
            self.assertEqual(fetched, ["https://www.qidian.com/book/2/"])
            self.assertEqual(read_metadata(output, "有简介")["description"], "旧简介")
            self.assertEqual(read_metadata(output, "换过来源")["description"], "简介 https://www.qidian.com/book/2/")


if __name__ == "__main__":
    unittest.main()
