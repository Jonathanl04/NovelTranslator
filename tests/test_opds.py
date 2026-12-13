from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import base64
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from novel_translator import settings
from novel_translator.opds import book_version, build_opds_feed, opds_authorized
from novel_translator.server import Handler

ATOM = "{http://www.w3.org/2005/Atom}"
ACQUISITION = "http://opds-spec.org/acquisition"


def make_novel(output: Path, translated: Path, name: str, chapters: int, cover: bool = False) -> None:
    source = output / name / "source"
    source.mkdir(parents=True)
    target = translated / name / "translated"
    target.mkdir(parents=True)
    if cover:
        (source / "cover.jpg").write_bytes(b"cover")
    for number in range(1, chapters + 1):
        (source / f"{number:03d}_c.txt").write_text(f"第{number}章\n\n正文", encoding="utf-8")
        (target / f"{number:03d}_c.txt").write_text(
            f"Chapter {number}\n\nBody {number}.", encoding="utf-8"
        )


class OpdsFeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.output = root / "output"
        self.translated = root / "translated"
        self.output.mkdir()
        self.translated.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def feed(self) -> ET.Element:
        return ET.fromstring(build_opds_feed(self.output, self.translated))

    def test_feed_lists_translated_novels_with_versioned_links_newest_first(self) -> None:
        make_novel(self.output, self.translated, "Older Book", 2)
        make_novel(self.output, self.translated, "Newer Book", 3, cover=True)
        make_novel(self.output, self.translated, "Untranslated", 0)
        for path in (self.translated / "Older Book" / "translated").iterdir():
            os.utime(path, (1_000_000, 1_000_000))

        entries = self.feed().findall(f"{ATOM}entry")

        self.assertEqual([e.findtext(f"{ATOM}title") for e in entries], ["Newer Book", "Older Book"])
        newer = entries[0]
        self.assertIsNone(newer.find(f"{ATOM}author"))
        links = {link.get("rel"): link for link in newer.findall(f"{ATOM}link")}
        href = links[ACQUISITION].get("href")
        self.assertTrue(href.startswith("/opds/books/Newer%20Book.epub?v=3-"))
        self.assertEqual(links[ACQUISITION].get("type"), "application/epub+zip")
        self.assertIn("http://opds-spec.org/image", links)

    def test_version_changes_when_chapter_added_or_retranslated(self) -> None:
        make_novel(self.output, self.translated, "Book", 1)
        first, _, _ = book_version("Book", self.output, self.translated)

        (self.output / "Book" / "source" / "002_c.txt").write_text("第2章\n\n正文", encoding="utf-8")
        self.assertEqual(book_version("Book", self.output, self.translated)[0], first)

        (self.translated / "Book" / "translated" / "002_c.txt").write_text("Chapter 2\n\nB.", encoding="utf-8")
        second, count, _ = book_version("Book", self.output, self.translated)
        self.assertEqual(count, 2)
        self.assertTrue(second.startswith("2-"))

        (self.translated / "Book" / "translated" / "001_c.txt").write_text(
            "Chapter 1\n\nA better translation.", encoding="utf-8"
        )
        self.assertNotEqual(book_version("Book", self.output, self.translated)[0], second)

    def test_basic_auth_only_enforced_when_password_set(self) -> None:
        def header(user: str, password: str) -> str:
            return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

        with patch.dict(os.environ, {"NOVEL_TRANSLATOR_OPDS_PASSWORD": ""}):
            self.assertTrue(opds_authorized(None))
        with patch.dict(
            os.environ,
            {"NOVEL_TRANSLATOR_OPDS_USERNAME": "reader", "NOVEL_TRANSLATOR_OPDS_PASSWORD": "s3cret"},
        ):
            self.assertTrue(opds_authorized(header("reader", "s3cret")))
            self.assertFalse(opds_authorized(header("reader", "wrong")))
            self.assertFalse(opds_authorized(header("other", "s3cret")))
            self.assertFalse(opds_authorized(None))
            self.assertFalse(opds_authorized("Basic !!!"))


class OpdsHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.output = root / "output"
        self.translated = root / "translated"
        make_novel(self.output, self.translated, "长生武尊", 2, cover=True)
        self._patches = [
            patch.object(settings, "OUTPUT_ROOT", self.output),
            patch.object(settings, "TRANSLATED_ROOT", self.translated),
            # Keep the feed from queueing title translations against a real backend.
            patch("novel_translator.bulk_translate.enqueue_novel_name_translation"),
            patch(
                "novel_translator.epub.ensure_translated_novel_name",
                side_effect=lambda novel, *_args, **_kwargs: novel,
            ),
        ]
        for item in self._patches:
            item.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        for item in reversed(self._patches):
            item.stop()
        self._tmp.cleanup()

    def get(self, path: str, auth: tuple[str, str] | None = None):
        request = urllib.request.Request(self.base + path)
        if auth:
            token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
            request.add_header("Authorization", f"Basic {token}")
        return urllib.request.urlopen(request, timeout=10)

    def test_feed_link_downloads_epub_and_cover(self) -> None:
        with self.get("/opds") as response:
            self.assertTrue(response.headers["Content-Type"].startswith("application/atom+xml"))
            feed = ET.fromstring(response.read())
        links = {link.get("rel"): link.get("href") for link in feed.find(f"{ATOM}entry").findall(f"{ATOM}link")}

        with self.get(links[ACQUISITION]) as response:
            self.assertEqual(response.headers["Content-Type"], "application/epub+zip")
            with zipfile.ZipFile(BytesIO(response.read())) as epub:
                self.assertIn("OEBPS/chapters/chapter-0002.xhtml", epub.namelist())
        with self.get(links["http://opds-spec.org/image"]) as response:
            self.assertEqual(response.read(), b"cover")

    def test_server_hangs_up_when_client_sends_close_among_other_tokens(self) -> None:
        import socket

        port = self.server.server_address[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"GET /opds HTTP/1.1\r\nhost: 127.0.0.1\r\n"
                b"connection: close, TE\r\nte: trailers\r\n\r\n"
            )
            data = b""
            while chunk := sock.recv(65536):  # raises socket.timeout if never closed
                data += chunk
        self.assertTrue(data.startswith(b"HTTP/1.1 200"))

    def test_password_protects_every_opds_path(self) -> None:
        env = {"NOVEL_TRANSLATOR_OPDS_USERNAME": "kindle", "NOVEL_TRANSLATOR_OPDS_PASSWORD": "pw"}
        with patch.dict(os.environ, env):
            for path in ("/opds", "/opds/books/%E9%95%BF%E7%94%9F%E6%AD%A6%E5%B0%8A.epub?v=1"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.get(path)
                self.assertEqual(caught.exception.code, 401)
                self.assertIn("Basic", caught.exception.headers["WWW-Authenticate"])
            with self.get("/opds", auth=("kindle", "pw")) as response:
                self.assertEqual(response.status, 200)


if __name__ == "__main__":
    unittest.main()
