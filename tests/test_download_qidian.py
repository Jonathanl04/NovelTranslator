import tests  # noqa: F401  (first: points data paths at a temp folder)
import io
import json
import unittest
from unittest.mock import Mock, patch

from scraper.download_qidian import (
    ChapterObfuscationError,
    ChapterAccessError,
    QidianCaptchaError,
    extract_book_info,
    extract_chapter_text,
    _fetch_chapter,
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
        with self.assertRaisesRegex(ChapterObfuscationError, "decoded in the browser"):
            extract_chapter_text(html, "第92章")

    def test_preserves_inline_text_and_numeric_paragraphs(self) -> None:
        html = '''<div class="chapter-wrapper"><div class="relative"><div class="print">
        <h1 class="title">标题<span>7</span></h1><main class="content">
        <p>第一<strong>句话</strong>。<span class="review">12</span></p>
        <p>1000</p><p>下一行<br>再一行</p></main></div></div></div>'''
        self.assertEqual(extract_chapter_text(html, "fallback"),
                         ("标题", "第一句话。\n1000\n下一行\n再一行"))

    def test_rejects_subscription_preview(self) -> None:
        with self.assertRaises(ChapterAccessError):
            extract_chapter_text('<main class="content lock-mask"><p>preview</p></main>', "title")

    def test_rejects_modern_ssr_subscription_preview(self) -> None:
        data = {"pageContext": {"pageProps": {"pageData": {
            "chapterInfo": {"vipStatus": 1, "isBuy": 0, "limitFree": 0}
        }}}}
        html = '<script id="vite-plugin-ssr_pageContext" type="application/json">' + json.dumps(data) + '</script>'
        with self.assertRaisesRegex(ChapterAccessError, "subscription preview"):
            extract_chapter_text(html, "title")

    def test_decodes_substituted_and_mirrored_font_glyphs(self) -> None:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.cu2quPen import Cu2QuPen
        from fontTools.pens.transformPen import TransformPen
        from fontTools.pens.ttGlyphPen import TTGlyphPen
        from fontTools.ttLib import TTFont
        from scraper.qidian_fonts import REFERENCE_FONT, decode_paragraphs

        source = TTFont(REFERENCE_FONT)
        glyph_set = source.getGlyphSet()
        glyphs = {".notdef": TTGlyphPen(None).glyph()}
        cmap = {}
        tokens = []
        for i, char in enumerate("四千年"):
            name = f"hidden{i}"
            pen = TTGlyphPen(None)
            converted = Cu2QuPen(pen, max_err=1, reverse_direction=True)
            flip = i == 1
            target = TransformPen(converted, (-1, 0, 0, 1, 1000, 0)) if flip else converted
            glyph_set[source.getBestCmap()[ord(char)]].draw(target)
            glyphs[name] = pen.glyph()
            cmap[0x3500 + i] = name
            tokens.append({"char": chr(0x3500 + i), "flip": flip})
        source.close()
        builder = FontBuilder(1000, isTTF=True)
        builder.setupGlyphOrder(list(glyphs))
        builder.setupCharacterMap(cmap)
        builder.setupGlyf(glyphs)
        builder.setupHorizontalMetrics({name: (1000, getattr(glyph, "xMin", 0)) for name, glyph in glyphs.items()})
        builder.setupHorizontalHeader(ascent=1000, descent=-200)
        builder.setupNameTable({"familyName": "Test", "styleName": "Regular"})
        builder.setupOS2(sTypoAscender=1000, sTypoDescender=-200, usWinAscent=1000, usWinDescent=200)
        builder.setupPost()
        output = io.BytesIO()
        builder.save(output)
        tokens.extend([{"char": "㐅", "flip": False}, {"char": "。", "flip": False}])
        self.assertEqual(decode_paragraphs([tokens], [output.getvalue()]), "四千年。")

    def test_rejects_ambiguous_glyph_match(self) -> None:
        import numpy as np
        from scraper.qidian_fonts import _identify_shapes
        reference = np.ones((2, 1600), dtype=np.float32) / 40
        with patch("scraper.qidian_fonts._reference", return_value=(["一", "二"], reference, None)):
            with self.assertRaisesRegex(ValueError, "confidently"):
                _identify_shapes([bytes([255]) * 1600])

    def test_browser_decodes_before_closing_the_page(self) -> None:
        data = {"pageContext": {"pageProps": {"pageData": {"chapterInfo": {
            "isBuy": 1, "vipStatus": 1,
            "randomFont": json.dumps({"data": [1, 2, 3]}),
            "fixedFontWoff2": "https://qdfont.qidian.com/font.woff2",
        }}}}}
        html = '''<div class="chapter-wrapper"><div class="relative"><div class="print">
        <h1 class="title">标题</h1><main class="content r-font-encrypt"><p>poison</p></main>
        </div></div></div><script id="vite-plugin-ssr_pageContext" type="application/json">'''
        html += json.dumps(data) + "</script>"
        ctx = Mock()
        page = ctx.new_page.return_value
        page.content.return_value = html
        def evaluate(_):
            self.assertFalse(page.close.called)
            return [[{"char": "字", "flip": False}]]
        page.evaluate.side_effect = evaluate
        response = ctx.request.get.return_value
        response.ok = True
        response.body.return_value = b"fixed-font"
        with patch("scraper.qidian_fonts.decode_paragraphs", return_value="正确的文字。") as decode:
            self.assertEqual(_fetch_chapter(ctx, "https://www.qidian.com/chapter/1/2/", "fallback"),
                             ("标题", "正确的文字。"))
        self.assertEqual(decode.call_args.args[1], [b"fixed-font", b"\x01\x02\x03"])
        page.close.assert_called_once()

    def test_browser_rejects_preview_before_font_fetch(self) -> None:
        ctx = Mock()
        ctx.new_page.return_value.content.return_value = '<main class="content lock-mask">preview</main>'
        with self.assertRaises(ChapterAccessError):
            _fetch_chapter(ctx, "https://www.qidian.com/chapter/1/2/", "title")
        ctx.request.get.assert_not_called()
        ctx.new_page.return_value.close.assert_called_once()

    def test_reports_qidian_captcha(self) -> None:
        html = '<script src="https://ssl.captcha.qq.com/TCaptcha.js"></script>'
        with self.assertRaisesRegex(QidianCaptchaError, "fresh cookies"):
            extract_book_info(html)


if __name__ == "__main__":
    unittest.main()
