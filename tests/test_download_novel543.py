import tests  # noqa: F401
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from novel_translator.server import downloader_for_url


URL = "https://www.novel543.com/0517654496/"


def chapter_page(title, body):
    return (
        f'<div class="chapter-content px-3"><h1> {title} </h1><div class="content py-5">'
        f'<div class="adBlock"><p>ad</p></div>{body}'
        "<div><p><span>溫馨提示: </span>notice</p></div></div></div>"
    )


class Novel543DownloaderTests(unittest.TestCase):
    def setUp(self):
        self.download = downloader_for_url(URL)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pages = {
            URL: '<meta name="og:novel:book_name" content="書名"/><meta name="og:image" content="https://img/c.jpg"/>',
            URL + "dir": (
                '<ul><li><a href="/0517654496/8096_3.html">最新</a></li></ul><ul class="flex all">'
                '<li><a href="/0517654496/8096_1.html">第1 章 開始</a></li>'
                '<li><a href="/0517654496/8096_2.html">第1章 中間</a></li>'
                '<li><a href="/0517654496/8096_3.html">番外</a></li></ul>'
            ),
            URL + "8096_1.html": chapter_page("第1 章 開始 (1/2)", "<p>一</p><p> </p><p>二</p>"),
            URL + "8096_1_2.html": chapter_page("第1 章 開始 (2/2)", "<p>三</p>"),
            URL + "8096_2.html": chapter_page("第1章 中間 (1/1)", "<p>第1章 中間四</p>"),
            URL + "8096_3.html": chapter_page("番外", "<p>番外五</p>"),
        }
        self.enterContext(patch("scraper.download_novel543.fetch_text", side_effect=self.pages.__getitem__))
        self.enterContext(patch("scraper.download_novel543.time.sleep"))
        self.cover = self.enterContext(patch("scraper.download_novel543.download_cover"))

    def read(self, novel, filename):
        return (self.root / novel / "source" / filename).read_text("utf-8")

    def test_joins_pages_and_drops_ads_and_notices(self):
        events = []
        result = self.download(URL, 1, 1, self.root, events.append)
        self.assertEqual(result["files"], ["001_第1章 開始.txt"])
        self.assertEqual(events[-1]["saved_file"], "001_第1章 開始.txt")
        self.assertEqual(self.read("書名", "001_第1章 開始.txt"), "第1章 開始\n\n一\n二\n三\n")
        self.assertEqual(self.cover.call_args.args[0], "https://img/c.jpg")

    def test_numbers_by_url_and_corrects_repeated_title_number(self):
        result = self.download(URL + "dir", 2, 9, self.root, novel="Existing", chapter_offset=4)
        self.assertEqual(result["files"], ["006_第2章 中間.txt", "007_番外.txt"])
        self.assertEqual(self.read("Existing", "006_第2章 中間.txt"), "第2章 中間\n\n四\n")
        self.assertEqual(self.read("Existing", "007_番外.txt"), "番外\n\n番外五\n")

    def test_wrong_second_page_does_not_save_partial_chapter(self):
        self.pages[URL + "8096_1_2.html"] = self.pages[URL + "8096_1.html"]
        with self.assertRaises(RuntimeError):
            self.download(URL, 1, 1, self.root)
        self.assertFalse(list(self.root.rglob("*.txt")))

    def test_unavailable_chapter_is_named_and_not_saved(self):
        self.pages[URL + "8096_2.html"] = chapter_page("章節錯誤2", "章節錯誤, 暫時看不了")
        with self.assertRaisesRegex(RuntimeError, "Chapter 2 .*unavailable"):
            self.download(URL, 1, 3, self.root)
        self.assertEqual([path.name for path in self.root.rglob("*.txt")], ["001_第1章 開始.txt"])

    def test_rejects_urls_without_a_book(self):
        with self.assertRaises(ValueError):
            self.download("https://www.novel543.com/bookstack/", 1, 1, self.root)


if __name__ == "__main__":
    unittest.main()
