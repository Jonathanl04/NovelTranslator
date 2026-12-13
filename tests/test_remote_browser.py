from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import json
import os
import socket
import sys
import threading
import time
import types
import unittest
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from novel_translator import remote_browser, server, settings
from novel_translator.errors import AppError
from novel_translator.remote_browser import BrowserSession, RemoteBrowser, clamp_viewport, normalize_url
from scraper import qidian_auth

AUTH_COOKIES = [
    {"name": "ywguid", "value": "1", "domain": ".qidian.com", "path": "/"},
    {"name": "ywkey", "value": "secret", "domain": ".qidian.com", "path": "/", "httpOnly": True},
]


class FakeInput:
    def __init__(self, page: FakePage, prefix: str) -> None:
        self.page = page
        self.prefix = prefix

    def __getattr__(self, name: str):
        def record(*args, **kwargs):
            if self.page.fail_on == name:
                raise RuntimeError(f"{name} failed\nCall log:\n  - details")
            self.page.log.append((f"{self.prefix}.{name}", *args, *sorted(kwargs.items())))

        return record


class FakePage:
    def __init__(self, context: FakeContext) -> None:
        self.context = context
        self.url = "about:blank"
        self.viewport_size: dict | None = None
        self.handlers: dict[str, list] = {}
        self.log: list[tuple] = []
        self.fail_on = ""
        self.mouse = FakeInput(self, "mouse")
        self.keyboard = FakeInput(self, "keyboard")

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def set_viewport_size(self, size: dict) -> None:
        self.viewport_size = dict(size)

    def goto(self, url: str, **kwargs) -> None:
        self.log.append(("goto", url))
        self.url = url

    def go_back(self, **kwargs) -> None:
        self.log.append(("back",))

    def close(self) -> None:
        self.context.pages.remove(self)
        for handler in self.handlers.get("close", []):
            handler(self)

    def title(self) -> str:
        return "起点中文网"

    def screenshot(self, **kwargs) -> bytes:
        return b"frame:" + self.url.encode()


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []
        self.handlers: dict[str, list] = {}
        self.cookie_jar: list[dict] = []
        self.closed = False
        self.pages.append(FakePage(self))

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def new_page(self) -> FakePage:
        return self.open_popup()

    def open_popup(self) -> FakePage:
        page = FakePage(self)
        self.pages.append(page)
        for handler in self.handlers.get("page", []):
            handler(page)
        return page

    def cookies(self, urls) -> list[dict]:
        return list(self.cookie_jar)

    def close(self) -> None:
        self.closed = True


class RemoteBrowserTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for item in (
            patch.object(settings, "DATA_ROOT", root / "data"),
            patch.object(qidian_auth, "COOKIES_PATH", root / "data" / "qidian_cookies.json"),
        ):
            item.start()
            self.addCleanup(item.stop)


class HelperTests(RemoteBrowserTestCase):
    def test_normalize_url_adds_https_and_rejects_other_schemes(self) -> None:
        self.assertEqual(normalize_url(" qidian.com/book/1 "), "https://qidian.com/book/1")
        self.assertEqual(normalize_url("localhost:8765"), "https://localhost:8765")
        self.assertEqual(normalize_url("http://example.com"), "http://example.com")
        for raw in ("", "file:///etc/passwd", "javascript://alert(1)", "https://"):
            with self.assertRaises(AppError):
                normalize_url(raw)

    def test_clamp_viewport_keeps_sizes_in_range(self) -> None:
        self.assertEqual(clamp_viewport(1000.6, "700"), {"width": 1000, "height": 700})
        self.assertEqual(clamp_viewport(10, 99999), {"width": 320, "height": 2160})
        with self.assertRaises(AppError):
            clamp_viewport("wide", 1)

    def test_save_browser_cookies_only_saves_changed_logins(self) -> None:
        self.assertFalse(qidian_auth.save_browser_cookies([{"name": "_csrfToken", "value": "x"}]))
        self.assertFalse(qidian_auth.is_logged_in())
        self.assertTrue(qidian_auth.save_browser_cookies(AUTH_COOKIES))
        self.assertEqual(qidian_auth.load_cookies(), AUTH_COOKIES)
        self.assertFalse(qidian_auth.save_browser_cookies(AUTH_COOKIES))


class ProfileLockTests(RemoteBrowserTestCase):
    def lock_profile(self, owner: str) -> Path:
        profile = remote_browser.profile_dir()
        profile.mkdir(parents=True)
        os.symlink(f"{owner}-9073", profile / "SingletonLock")
        os.symlink("1234", profile / "SingletonCookie")
        os.symlink("/tmp/gone/SingletonSocket", profile / "SingletonSocket")
        (profile / "Local State").write_text("{}", encoding="utf-8")
        return profile

    def test_lock_from_another_host_is_cleared_and_the_profile_kept(self) -> None:
        profile = self.lock_profile("old-container")
        launches: list[FakeContext] = []
        browser = RemoteBrowser()
        self.addCleanup(browser.close)
        with fake_patchright(launches):
            browser.call(lambda session: None)
        self.assertEqual(sorted(path.name for path in profile.iterdir()), ["Local State"])

    def test_lock_from_this_host_is_left_for_chromium(self) -> None:
        profile = self.lock_profile(socket.gethostname())
        remote_browser.clear_foreign_profile_lock()
        self.assertTrue((profile / "SingletonLock").is_symlink())
        self.assertTrue((profile / "SingletonSocket").is_symlink())

    def test_no_lock_is_fine(self) -> None:
        remote_browser.profile_dir().mkdir(parents=True)
        remote_browser.clear_foreign_profile_lock()


class BrowserSessionTests(RemoteBrowserTestCase):
    def test_events_reach_the_page_in_order(self) -> None:
        context = FakeContext()
        session = BrowserSession(context)
        page = context.pages[0]

        state = session.handle_events(
            [
                {"type": "resize", "width": 900, "height": 600},
                {"type": "mousedown", "x": 10, "y": 20, "button": "right", "clicks": 2},
                {"type": "mouseup", "x": 10, "y": 20, "button": "bogus"},
                {"type": "wheel", "x": 1, "y": 2, "dx": 0, "dy": 120},
                {"type": "type", "text": "a"},
                {"type": "press", "key": "Control+a"},
                {"type": "text", "text": "粘贴"},
                {"type": "goto", "url": "www.qidian.com"},
            ]
        )

        self.assertEqual(page.viewport_size, {"width": 900, "height": 600})
        self.assertEqual(
            page.log,
            [
                ("mouse.move", 10.0, 20.0),
                ("mouse.down", ("button", "right"), ("click_count", 2)),
                ("mouse.move", 10.0, 20.0),
                ("mouse.up", ("button", "left"), ("click_count", 1)),
                ("mouse.move", 1.0, 2.0),
                ("mouse.wheel", 0.0, 120.0),
                ("keyboard.type", "a"),
                ("keyboard.press", "Control+a"),
                ("keyboard.insert_text", "粘贴"),
                ("goto", "https://www.qidian.com"),
            ],
        )
        self.assertEqual(
            state,
            {"url": "https://www.qidian.com", "title": "起点中文网", "tabs": 1, "qidian_logged_in": False, "error": ""},
        )

    def test_a_failed_event_is_reported_without_dropping_the_rest(self) -> None:
        context = FakeContext()
        session = BrowserSession(context)
        page = context.pages[0]
        page.fail_on = "press"

        state = session.handle_events(
            [
                {"type": "press", "key": "NotAKey"},
                {"type": "goto", "url": "file:///etc/passwd"},
                {"type": "type", "text": "x"},
            ]
        )

        self.assertEqual(state["error"], "press failed")
        self.assertEqual(page.log, [("keyboard.type", "x")])
        self.assertIn("Unknown browser event", session.handle_events([{"type": "explode"}])["error"])

    def test_popups_take_over_until_closed(self) -> None:
        context = FakeContext()
        session = BrowserSession(context)
        session.handle_events([{"type": "resize", "width": 800, "height": 500}])
        original = context.pages[0]

        popup = context.open_popup()
        self.assertIs(session.page(), popup)
        self.assertEqual(popup.viewport_size, {"width": 800, "height": 500})
        self.assertEqual(session.state()["tabs"], 2)

        session.handle_events([{"type": "close_tab"}])
        self.assertIs(session.page(), original)
        # The last tab stays open.
        session.handle_events([{"type": "close_tab"}])
        self.assertEqual(context.pages, [original])

    def test_qidian_login_cookies_are_saved_for_downloads(self) -> None:
        context = FakeContext()
        session = BrowserSession(context)
        self.assertFalse(session.state()["qidian_logged_in"])

        context.cookie_jar = AUTH_COOKIES
        session.next_cookie_sync = 0
        self.assertTrue(session.state()["qidian_logged_in"])
        self.assertEqual(qidian_auth.load_cookies(), AUTH_COOKIES)


class FakePlaywright:
    def __init__(self, launches: list[FakeContext], fail: str = "") -> None:
        self.launches = launches
        self.fail = fail
        self.chromium = self

    def launch(self, **kwargs):
        browser = types.SimpleNamespace(close=lambda: None)
        page = types.SimpleNamespace(evaluate=lambda script: "Mozilla/5.0 HeadlessChrome/156.0.0.0 Safari/537.36")
        browser.new_page = lambda: page
        return browser

    def launch_persistent_context(self, profile: str, **kwargs) -> FakeContext:
        if self.fail:
            raise RuntimeError(self.fail)
        context = FakeContext()
        context.user_agent = kwargs["user_agent"]
        context.thread = threading.current_thread()
        self.launches.append(context)
        return context


@contextmanager
def fake_patchright(launches: list[FakeContext], fail: str = ""):
    module = types.ModuleType("patchright.sync_api")

    @contextmanager
    def sync_playwright():
        yield FakePlaywright(launches, fail)

    module.sync_playwright = sync_playwright
    with patch.dict(sys.modules, {"patchright": types.ModuleType("patchright"), "patchright.sync_api": module}):
        yield


class RemoteBrowserTests(RemoteBrowserTestCase):
    def test_jobs_share_one_browser_thread_and_it_closes_when_idle(self) -> None:
        launches: list[FakeContext] = []
        browser = RemoteBrowser()
        self.addCleanup(browser.close)
        with fake_patchright(launches), patch.object(remote_browser, "IDLE_TIMEOUT_SECONDS", 0.2):
            threads = {browser.call(lambda session: threading.current_thread()) for _ in range(3)}
            self.assertEqual(len(threads), 1)
            self.assertEqual(len(launches), 1)
            self.assertEqual(launches[0].thread, threads.pop())
            self.assertEqual(launches[0].user_agent, "Mozilla/5.0 Chrome/156.0.0.0 Safari/537.36")

            deadline = time.monotonic() + 5
            while not launches[0].closed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(launches[0].closed)

            browser.call(lambda session: None)
            self.assertEqual(len(launches), 2)

    def test_startup_failure_is_reported_and_retried(self) -> None:
        browser = RemoteBrowser()
        self.addCleanup(browser.close)
        with fake_patchright([], fail="Executable doesn't exist\nCall log: ..."):
            with self.assertRaises(AppError) as raised:
                browser.call(lambda session: None)
        self.assertEqual(raised.exception.status, 503)
        self.assertEqual(str(raised.exception), "Could not start the browser: Executable doesn't exist")

        launches: list[FakeContext] = []
        with fake_patchright(launches):
            self.assertEqual(browser.call(lambda session: "ok"), "ok")


class BrowserRouteTests(RemoteBrowserTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.context = FakeContext()
        self.session = BrowserSession(self.context)
        patcher = patch.object(server.remote_browser, "call", lambda job: job(self.session))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def test_frame_sends_the_image_and_state_and_skips_unchanged_frames(self) -> None:
        with urllib.request.urlopen(self.base + "/api/browser/frame", timeout=5) as response:
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            self.assertEqual(response.read(), b"frame:about:blank")
            etag = response.headers["ETag"]
            state = json.loads(response.headers["X-Browser-State"])
        self.assertEqual(state["title"], "起点中文网")

        request = urllib.request.Request(self.base + "/api/browser/frame", headers={"If-None-Match": etag})
        with self.assertRaises(HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 304)
        self.assertIn("X-Browser-State", raised.exception.headers)

    def test_events_route_runs_events_and_validates_the_list(self) -> None:
        def post(body: dict) -> dict:
            request = urllib.request.Request(
                self.base + "/api/browser/events",
                data=json.dumps(body).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return json.loads(response.read())
            except HTTPError as exc:
                return {"status": exc.code, **json.loads(exc.read())}

        state = post({"events": [{"type": "goto", "url": "qidian.com"}]})
        self.assertEqual(state["url"], "https://qidian.com")
        self.assertEqual(post({"events": "click"}), {"status": 400, "error": "events must be a list."})


if __name__ == "__main__":
    unittest.main()
