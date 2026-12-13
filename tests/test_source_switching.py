from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from novel_translator.chapters import novel_metadata
from scraper import download_twkan
from scraper.library import save_source_url, source_history, validate_chapter_range


class SourceSwitchingTests(unittest.TestCase):
    def test_save_source_url_keeps_history_of_switched_sources(self) -> None:
        with TemporaryDirectory() as tmp:
            source_dir = Path(tmp) / "Book" / "source"
            source_dir.mkdir(parents=True)
            (source_dir.parent / "metadata.json").write_text(
                json.dumps({"source_url": "https://twkan.com/book/1.html", "translated_name": "Book"}),
                encoding="utf-8",
            )

            save_source_url(source_dir, "Book", "https://twkan.com/book/1.html", 0, since_chapter=5)
            save_source_url(source_dir, "Book", "https://www.69shuba.com/book/2.htm", 3, since_chapter=120)
            save_source_url(source_dir, "Book", "https://www.69shuba.com/book/2.htm", 3, since_chapter=150)

            metadata = json.loads((source_dir.parent / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["source_url"], "https://www.69shuba.com/book/2.htm")
            self.assertEqual(metadata["chapter_offset"], 3)
            self.assertEqual(metadata["translated_name"], "Book")
            self.assertEqual(
                [(item["url"], item["chapter_offset"], item["since_chapter"]) for item in metadata["sources"]],
                [
                    ("https://twkan.com/book/1.html", 0, None),
                    ("https://www.69shuba.com/book/2.htm", 3, 120),
                ],
            )

    def test_legacy_metadata_reports_its_source_as_history(self) -> None:
        history = source_history({"source_url": "https://twkan.com/book/1.html"})

        self.assertEqual(history[0]["url"], "https://twkan.com/book/1.html")
        self.assertEqual(history[0]["chapter_offset"], 0)

    def test_offset_cannot_number_chapters_below_one(self) -> None:
        validate_chapter_range(5, 10, -4)
        with self.assertRaises(ValueError):
            validate_chapter_range(5, 10, -5)

    def test_download_into_existing_book_applies_chapter_offset(self) -> None:
        chapters = [(number, f"第{number}章", f"https://twkan.com/txt/9/{number}") for number in range(1, 6)]
        with TemporaryDirectory() as tmp:
            output = Path(tmp)
            existing = output / "我的書" / "source"
            existing.mkdir(parents=True)
            (existing / "cover.jpg").write_bytes(b"cover")
            (existing / "010_old.txt").write_text("old\n\nold", encoding="utf-8")

            with patch.object(download_twkan, "fetch_text", return_value="<html></html>"), patch.object(
                download_twkan, "extract_book_name", return_value="Different Title"
            ), patch.object(download_twkan, "extract_cover_url", return_value="https://img/cover.jpg"), patch.object(
                download_twkan, "extract_chapter_links", return_value=chapters
            ), patch.object(
                download_twkan,
                "extract_chapter_text",
                side_effect=lambda _html, title: (title, "正文"),
            ), patch.object(download_twkan, "download_cover") as download_cover, patch.object(
                download_twkan, "CHAPTER_DELAY", 0
            ):
                result = download_twkan.download_range(
                    "https://twkan.com/book/9.html",
                    2,
                    3,
                    output,
                    novel="我的書",
                    chapter_offset=8,
                )

            self.assertEqual(result["novel"], "我的書")
            self.assertFalse((output / "Different Title").exists())
            download_cover.assert_not_called()
            self.assertEqual(
                sorted(path.name for path in existing.glob("*.txt")),
                ["010_第2章.txt", "011_第3章.txt"],
            )
            metadata = json.loads((output / "我的書" / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["chapter_offset"], 8)
            self.assertEqual(metadata["sources"][-1]["since_chapter"], 10)

    def test_novel_metadata_reports_source_and_chapter_progress(self) -> None:
        with TemporaryDirectory() as tmp:
            output = Path(tmp)
            source = output / "Book" / "source"
            source.mkdir(parents=True)
            for name in ("001_One.txt", "002_Two.txt", "017_Seventeen.txt"):
                (source / name).write_text("Title\n\nBody", encoding="utf-8")
            save_source_url(source, "Book", "https://twkan.com/book/1.html", 2, since_chapter=17)

            metadata = novel_metadata("Book", output, enqueue_name=False)

            self.assertEqual(metadata["chapter_count"], 3)
            self.assertEqual(metadata["translated_count"], 0)
            self.assertEqual(metadata["last_chapter_number"], 17)
            self.assertEqual(metadata["chapter_offset"], 2)
            self.assertEqual(metadata["sources"][-1]["url"], "https://twkan.com/book/1.html")


if __name__ == "__main__":
    unittest.main()
