import unittest

from scraper.download_qidian import (
    ChapterObfuscationError,
    QidianCaptchaError,
    extract_book_info,
    extract_chapter_text,
    infer_book_id,
)


class QidianDownloaderTests(unittest.TestCase):
    def test_infer_book_id(self) -> None:
        self.assertEqual(
            infer_book_id("https://www.qidian.com/book/1049492562/"),
            "1049492562",
        )

    def test_extract_normal_chapter(self) -> None:
        html = """
        <div class="chapter-wrapper"><div class="relative"><div class="print">
          <h1 class="title">第1章 正常章节</h1>
          <main class="content"><p>第一段。</p><p>第二段。</p></main>
        </div></div></div>
        """
        title, content = extract_chapter_text(html, "fallback")
        self.assertEqual(title, "第1章 正常章节")
        self.assertEqual(content, "第一段。\n第二段。")

    def test_rejects_protected_font_content(self) -> None:
        html = """
        <div class="chapter-wrapper"><div class="relative"><div class="print">
          <h1 class="title">第92章</h1>
          <main class="content r-font-encrypt">
            <p class="p0 content-text"><y4983>㽟</y4983><yla83>㐈</yla83></p>
          </main>
        </div></div></div>
        """
        with self.assertRaisesRegex(ChapterObfuscationError, "glyph OCR"):
            extract_chapter_text(html, "第92章")

    def test_reports_qidian_captcha(self) -> None:
        html = '<script src="https://ssl.captcha.qq.com/TCaptcha.js"></script>'
        with self.assertRaisesRegex(QidianCaptchaError, "fresh cookies"):
            extract_book_info(html)


if __name__ == "__main__":
    unittest.main()
