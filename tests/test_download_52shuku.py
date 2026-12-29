import tests  # noqa: F401
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from novel_translator.server import downloader_for_url


URL = "https://www.52shuku.net/jiakong/28_b/bjX32.html"


class ShukuDownloaderTests(unittest.TestCase):
    def setUp(self):
        self.download = downloader_for_url(URL)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pages = {URL: '<h1 class="article-title">书名_作者【完结】</h1>'}
        for i, body in enumerate([
            "<p>文案</p><p>第1章 开始</p><p>一<a>二</a>",
            "<p>三</p>",
            "<p>四</p><p>第2章 中间</p><p>五</p>",
            "<p>第3章 番外</p><p>六</p><p>↑</p><p>小贴士:52书库</p>",
        ], 2):
            path = f"bjX32_{i}.html"
            self.pages[URL] += f'<li class="mulu"><a href="{path}">第{i-1}页</a></li>'
            self.pages[URL.replace("bjX32.html", path)] = (
                f'<article class="article-content">{body}<p>哦豁，52书库</p><p>传送门：链接</p></article>'
            )
        self.enterContext(patch("scraper.download_52shuku.fetch_text", side_effect=self.pages.__getitem__))
        self.enterContext(patch("scraper.download_52shuku.time.sleep"))

    def test_stitches_pages_and_stops_at_next_heading(self):
        events = []
        result = self.download(URL, 1, 1, self.root, events.append)
        self.assertEqual(result["files"], ["001_第1章 开始.txt"])
        path = self.root / "书名" / "source" / events[-1]["saved_file"]
        self.assertEqual(path.read_text("utf-8"), "第1章 开始\n\n一二\n三\n四\n")

    def test_later_range_with_offset_and_final_chapter(self):
        result = self.download(URL, 2, 9, self.root, novel="Existing", chapter_offset=4)
        self.assertEqual(result["files"], ["006_第2章 中间.txt", "007_第3章 番外.txt"])
        path = self.root / "Existing" / "source" / result["files"][-1]
        self.assertEqual(path.read_text("utf-8"), "第3章 番外\n\n六\n")

    def test_missing_page_does_not_save_partial_chapter(self):
        self.pages[URL.replace(".html", "_3.html")] = "<html>Unavailable</html>"
        with self.assertRaises(RuntimeError):
            self.download(URL, 1, 1, self.root)
        self.assertFalse(list(self.root.rglob("*.txt")))

    def test_seek_skips_earlier_pages_and_handles_continuations(self):
        self.pages[URL] = '<h1 class="article-title">书名</h1>'
        for i in range(1, 33):
            self.pages[URL] += f'<li class="mulu"><a href="{i}.html">{i}</a></li>'
            if i >= 17:
                heading = f"<p>第{i // 2}章 标题</p>" if i % 2 == 0 else ""
                self.pages[URL.replace("bjX32.html", f"{i}.html")] = (
                    f'<article class="article-content">{heading}<p>page {i}</p></article>'
                )
        result = self.download(URL, 14, 14, self.root)
        path = self.root / "书名" / "source" / result["files"][0]
        self.assertEqual(path.read_text("utf-8"), "第14章 标题\n\npage 28\npage 29\n")
