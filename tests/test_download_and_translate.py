from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from novel_translator import bulk_translate, server, settings


class DownloadAndTranslateTests(unittest.TestCase):
    """A download can queue each chapter for translation as soon as it is saved."""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        self.output = root / "output"
        self.output.mkdir()
        patches = [
            patch.object(settings, "OUTPUT_ROOT", self.output),
            patch.object(settings, "TRANSLATED_ROOT", root / "translated"),
            patch.object(settings, "DATA_ROOT", root / "data"),
            patch.object(
                bulk_translate,
                "load_config",
                return_value={"glossary_strategy": "full", "translation_concurrency": 2},
            ),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.translated: list[tuple[str, bool]] = []
        self.translated_event = threading.Event()

        def translate(novel, filename, populate_glossary=True, on_glossary_ready=None, **kwargs):
            if on_glossary_ready is not None:
                on_glossary_ready([])
            self.translated.append((filename, populate_glossary))
            self.translated_event.set()
            return {"filename": filename}

        translate_patch = patch.object(bulk_translate, "translate_chapter", translate)
        translate_patch.start()
        self.addCleanup(translate_patch.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        worker = bulk_translate._bulk_workers.get("Book")
        if worker is not None:
            worker.join(5)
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

    def wait_for(self, condition, message: str):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.02)
        self.fail(message)

    def gated_downloader(self, gate: threading.Event, chapters: int = 3):
        def downloader(url, start, end, output_root, progress, novel=None, chapter_offset=0):
            source = output_root / "Book" / "source"
            source.mkdir(parents=True, exist_ok=True)
            progress({"stage": "downloading", "current": 0, "total": chapters, "novel": "Book"})
            files = []
            for number in range(1, chapters + 1):
                name = f"{number:03d}_Chapter.txt"
                (source / name).write_text(f"第{number}章\n\n正文", encoding="utf-8")
                files.append(name)
                progress(
                    {
                        "stage": "downloading",
                        "current": number,
                        "total": chapters,
                        "novel": "Book",
                        "saved_file": name,
                    }
                )
                if number == 1:
                    # Hold the rest of the download until the first chapter is translated.
                    assert gate.wait(5), "first chapter was not translated during the download"
            return {"novel": "Book", "chapter_count": len(files), "files": files}

        return downloader

    def test_chapters_translate_while_the_download_is_still_running(self) -> None:
        gate = threading.Event()
        with patch.object(server, "downloader_for_url", return_value=self.gated_downloader(gate)):
            self.call(
                "POST",
                "/api/scrape",
                {"url": "https://twkan.com/book/1.html", "start": 1, "end": 3, "translate_mode": "only"},
            )
            self.assertTrue(self.translated_event.wait(5))
            # The download is still waiting on chapter 2 while chapter 1 is translated.
            self.assertTrue(self.call("GET", "/api/scrape")["running"])
            self.assertEqual(self.translated, [("001_Chapter.txt", False)])
            during = self.call("GET", "/api/bulk-translate?novel=Book")
            self.assertTrue(during["running"])
            self.assertTrue(during["following"])
            gate.set()
            self.wait_for(lambda: not self.call("GET", "/api/scrape")["running"], "download did not finish")
            final = self.wait_for(
                lambda: (state := self.call("GET", "/api/bulk-translate?novel=Book"))
                and not state["running"]
                and state,
                "translation did not finish",
            )

        scrape = self.call("GET", "/api/scrape")
        self.assertEqual(scrape["translate_queued"], 3)
        self.assertFalse(final["following"])
        self.assertEqual(
            [(item["filename"], item["status"], item["mode"]) for item in final["items"]],
            [
                ("001_Chapter.txt", "done", "only"),
                ("002_Chapter.txt", "done", "only"),
                ("003_Chapter.txt", "done", "only"),
            ],
        )
        self.assertEqual([name for name, _ in self.translated], [item["filename"] for item in final["items"]])

    def test_download_only_queues_nothing(self) -> None:
        gate = threading.Event()
        gate.set()
        with patch.object(server, "downloader_for_url", return_value=self.gated_downloader(gate)):
            self.call("POST", "/api/scrape", {"url": "https://twkan.com/book/1.html", "start": 1, "end": 3})
            self.wait_for(lambda: not self.call("GET", "/api/scrape")["running"], "download did not finish")

        self.assertEqual(self.translated, [])
        self.assertEqual(self.call("GET", "/api/bulk-translate?novel=Book")["items"], [])

    def test_rejects_unknown_translate_mode(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.call(
                "POST",
                "/api/scrape",
                {"url": "https://twkan.com/book/1.html", "start": 1, "end": 3, "translate_mode": "name"},
            )
        self.assertEqual(caught.exception.code, 400)

    def test_aborting_translation_stops_queueing_but_not_the_download(self) -> None:
        gate = threading.Event()
        with patch.object(server, "downloader_for_url", return_value=self.gated_downloader(gate)):
            self.call(
                "POST",
                "/api/scrape",
                {"url": "https://twkan.com/book/1.html", "start": 1, "end": 3, "translate_mode": "full"},
            )
            self.assertTrue(self.translated_event.wait(5))
            self.call("POST", "/api/bulk-translate/abort", {"novel": "Book"})
            gate.set()
            state = self.wait_for(
                lambda: (scrape := self.call("GET", "/api/scrape")) and not scrape["running"] and scrape,
                "download did not finish",
            )

        self.assertEqual(state["stage"], "done")
        self.assertEqual(state["translate_queued"], 1)
        self.assertEqual(self.translated, [("001_Chapter.txt", True)])
        self.assertEqual(len(self.call("GET", "/api/chapters?novel=Book")), 3)


if __name__ == "__main__":
    unittest.main()
