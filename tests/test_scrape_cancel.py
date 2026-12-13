from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from novel_translator import server, settings


class ScrapeCancelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        self.output = root / "output"
        self.output.mkdir()
        patches = [
            patch.object(settings, "OUTPUT_ROOT", self.output),
            patch.object(settings, "TRANSLATED_ROOT", root / "translated"),
            patch.object(settings, "DATA_ROOT", root / "data"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    def wait_until_stopped(self) -> dict:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.call("GET", "/api/scrape")
            if not state["running"]:
                return state
            time.sleep(0.02)
        self.fail("download did not stop")

    def test_cancel_stops_download_after_current_chapter(self) -> None:
        first_saved = threading.Event()

        def fake_downloader(url, start, end, output_root, progress, novel=None, chapter_offset=0):
            source = output_root / "Book" / "source"
            source.mkdir(parents=True)
            (source / "001_One.txt").write_text("One\n\nBody", encoding="utf-8")
            progress({"stage": "downloading", "current": 1, "total": 3, "novel": "Book"})
            first_saved.set()
            for _ in range(500):  # the next chapter keeps "downloading" until cancelled
                time.sleep(0.01)
                progress({"stage": "downloading", "current": 1, "total": 3, "novel": "Book"})
            raise AssertionError("download was not cancelled")

        with patch.object(server, "downloader_for_url", return_value=fake_downloader):
            self.call("POST", "/api/scrape", {"url": "https://twkan.com/book/1.html", "start": 1, "end": 3})
            self.assertTrue(first_saved.wait(5))
            cancelling = self.call("POST", "/api/scrape/cancel")
            self.assertTrue(cancelling["cancelling"])
            state = self.wait_until_stopped()

        self.assertEqual(state["stage"], "cancelled")
        self.assertFalse(state["cancelling"])
        self.assertEqual(state["novel"], "Book")
        self.assertIn("1 chapter was saved", state["message"])
        self.assertTrue((self.output / "Book" / "source" / "001_One.txt").exists())
        self.assertEqual(len(self.call("GET", "/api/chapters?novel=Book")), 1)

    def test_cancel_without_running_download_changes_nothing(self) -> None:
        self.wait_until_stopped()
        state = self.call("POST", "/api/scrape/cancel")

        self.assertFalse(state["running"])
        self.assertFalse(state["cancelling"])


if __name__ == "__main__":
    unittest.main()
