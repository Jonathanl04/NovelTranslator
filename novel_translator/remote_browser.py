"""A Chromium on the server that the web UI shows and drives.

Logging in to a site from the Browser page leaves the session in a persistent
profile under the data directory, and Qidian login cookies are copied to where
the Qidian downloader reads them.
"""

from __future__ import annotations

import os
import queue
import socket
import threading
import time
import urllib.parse
from concurrent.futures import Future
from typing import Any, Callable

from scraper import qidian_auth

from . import settings
from .errors import AppError

IDLE_TIMEOUT_SECONDS = 600
CALL_TIMEOUT_SECONDS = 60
NAVIGATION_TIMEOUT_MS = 30_000
COOKIE_SYNC_SECONDS = 2
QIDIAN_COOKIE_URLS = ["https://www.qidian.com/"]
DEFAULT_VIEWPORT = {"width": 1280, "height": 800}
MIN_VIEWPORT = (320, 240)
MAX_VIEWPORT = (3840, 2160)
MOUSE_BUTTONS = {"left", "middle", "right"}
FRAME_QUALITY = 80

Job = Callable[["BrowserSession"], Any]


def profile_dir():
    return settings.DATA_ROOT / "browser-profile"


def clear_foreign_profile_lock() -> None:
    """Drops a profile lock left by another host, which Chromium won't take over.

    The lock is a "hostname-pid" symlink. Recreating the Docker container while
    Chromium runs leaves one behind that names the old container's hostname, and
    Chromium then exits on every launch. It recovers locks from this host itself.
    """
    lock = profile_dir() / "SingletonLock"
    try:
        owner = os.readlink(lock).rpartition("-")[0]
    except OSError:
        return
    if owner != socket.gethostname():
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (profile_dir() / name).unlink(missing_ok=True)


def normalize_url(raw: str) -> str:
    url = raw.strip()
    if not url:
        raise AppError("Enter a web address.")
    if "://" not in url:
        url = f"https://{url}"
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AppError("Only http and https addresses can be opened.")
    return url


def clamp_viewport(width: Any, height: Any) -> dict[str, int]:
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError) as exc:
        raise AppError("width and height must be whole numbers.") from exc
    return {
        "width": max(MIN_VIEWPORT[0], min(MAX_VIEWPORT[0], width)),
        "height": max(MIN_VIEWPORT[1], min(MAX_VIEWPORT[1], height)),
    }


def first_line(exc: Exception) -> str:
    # Playwright errors append a multi-line call log.
    return str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__


class BrowserSession:
    """Owns the Playwright context; only touched from the browser thread."""

    def __init__(self, context) -> None:
        self.context = context
        self.viewport = dict(DEFAULT_VIEWPORT)
        # Open pages, oldest first. The newest is shown, so popups such as
        # OAuth windows take over until they close.
        self.pages: list[Any] = []
        self.closed = False
        self.qidian_logged_in = qidian_auth.is_logged_in()
        self.next_cookie_sync = 0.0
        context.on("close", self._on_close)
        context.on("page", self._add_page)
        for page in context.pages:
            self._add_page(page)

    def _on_close(self, _context) -> None:
        self.closed = True

    def _add_page(self, page) -> None:
        if page in self.pages:
            return
        self.pages.append(page)
        page.on("close", self._remove_page)
        # Nobody can see a native dialog here, and dismissing confirms would
        # cancel whatever the page asked about.
        page.on("dialog", lambda dialog: dialog.accept())

    def _remove_page(self, page) -> None:
        if page in self.pages:
            self.pages.remove(page)

    def page(self):
        if not self.pages:
            self._add_page(self.context.new_page())
        page = self.pages[-1]
        if page.viewport_size != self.viewport:
            page.set_viewport_size(self.viewport)
        return page

    def frame(self) -> tuple[bytes, dict[str, Any]]:
        page = self.page()
        image = page.screenshot(type="jpeg", quality=FRAME_QUALITY, caret="initial", timeout=15_000)
        return image, self.state()

    def state(self) -> dict[str, Any]:
        self.sync_cookies()
        page = self.page()
        try:
            title = page.title()
        except Exception:
            title = ""  # The page is between documents.
        return {
            "url": page.url,
            "title": title,
            "tabs": len(self.pages),
            "qidian_logged_in": self.qidian_logged_in,
        }

    def sync_cookies(self) -> None:
        now = time.monotonic()
        if now < self.next_cookie_sync:
            return
        self.next_cookie_sync = now + COOKIE_SYNC_SECONDS
        qidian_auth.save_browser_cookies(self.context.cookies(QIDIAN_COOKIE_URLS))
        self.qidian_logged_in = qidian_auth.is_logged_in()

    def handle_events(self, events: list[Any]) -> dict[str, Any]:
        error = ""
        for event in events:
            if not isinstance(event, dict):
                raise AppError("Each browser event must be an object.")
            try:
                self.handle_event(event)
            except Exception as exc:
                # Keep going so one failed key or click doesn't drop the rest.
                error = error or first_line(exc)
        state = self.state()
        state["error"] = error
        return state

    def handle_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "resize":
            self.viewport = clamp_viewport(event.get("width"), event.get("height"))
        page = self.page()
        if kind in {"mousemove", "mousedown", "mouseup", "wheel"}:
            page.mouse.move(float(event.get("x", 0)), float(event.get("y", 0)))
            button = event.get("button") if event.get("button") in MOUSE_BUTTONS else "left"
            clicks = max(1, min(3, int(event.get("clicks", 1) or 1)))
            if kind == "mousedown":
                page.mouse.down(button=button, click_count=clicks)
            elif kind == "mouseup":
                page.mouse.up(button=button, click_count=clicks)
            elif kind == "wheel":
                page.mouse.wheel(float(event.get("dx", 0)), float(event.get("dy", 0)))
        elif kind == "type":
            # Sends key events per character, unlike pasted text.
            page.keyboard.type(str(event.get("text", "")))
        elif kind == "text":
            page.keyboard.insert_text(str(event.get("text", "")))
        elif kind == "press":
            page.keyboard.press(str(event.get("key", "")))
        elif kind == "goto":
            page.goto(normalize_url(str(event.get("url", ""))), wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
        elif kind == "back":
            page.go_back(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
        elif kind == "forward":
            page.go_forward(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
        elif kind == "reload":
            page.reload(wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
        elif kind == "close_tab":
            if len(self.pages) > 1:
                page.close()
        elif kind != "resize":
            raise AppError(f"Unknown browser event: {kind}")


def headful_user_agent(pw) -> str:
    """Chromium's user agent without the headless marker sites treat as a bot."""
    browser = pw.chromium.launch(channel="chromium", headless=True)
    try:
        return browser.new_page().evaluate("navigator.userAgent").replace("HeadlessChrome", "Chrome")
    finally:
        browser.close()


class RemoteBrowser:
    """Runs jobs against one shared browser on a dedicated thread.

    Playwright's sync API only works from the thread that started it, so
    request threads queue jobs here. Chromium starts on the first job and
    closes after IDLE_TIMEOUT_SECONDS without one.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: queue.Queue | None = None
        self._thread: threading.Thread | None = None

    def call(self, job: Job) -> Any:
        future: Future = Future()
        with self._lock:
            if self._jobs is None:
                self._jobs = queue.Queue()
                self._thread = threading.Thread(
                    target=self._run,
                    args=(self._jobs, self._thread),
                    name="remote-browser",
                    daemon=True,
                )
                self._thread.start()
            self._jobs.put((job, future))
        try:
            return future.result(timeout=CALL_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise AppError("The browser is not responding.", 504) from exc

    def close(self) -> None:
        with self._lock:
            jobs, thread, self._jobs = self._jobs, self._thread, None
        if jobs is not None:
            jobs.put(None)
        if thread is not None:
            thread.join(timeout=10)

    def _run(self, jobs: queue.Queue, previous: threading.Thread | None) -> None:
        failure = "The browser closed unexpectedly. Try again."
        try:
            # The last browser must release the profile before it can reopen.
            if previous is not None:
                previous.join()
            from patchright.sync_api import sync_playwright

            with sync_playwright() as pw:
                profile_dir().mkdir(parents=True, exist_ok=True)
                clear_foreign_profile_lock()
                context = pw.chromium.launch_persistent_context(
                    str(profile_dir()),
                    channel="chromium",
                    headless=True,
                    viewport=DEFAULT_VIEWPORT,
                    user_agent=headful_user_agent(pw),
                    args=["--disable-dev-shm-usage"],
                )
                try:
                    self._serve(jobs, BrowserSession(context))
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            failure = f"Could not start the browser: {first_line(exc)}"
        finally:
            with self._lock:
                if self._jobs is jobs:
                    self._jobs = None
            # Nothing can be queued here any more; fail whatever is left.
            while True:
                try:
                    item = jobs.get_nowait()
                except queue.Empty:
                    break
                if item is not None and item[1].set_running_or_notify_cancel():
                    item[1].set_exception(AppError(failure, 503))

    def _serve(self, jobs: queue.Queue, session: BrowserSession) -> None:
        while not session.closed:
            try:
                item = jobs.get(timeout=IDLE_TIMEOUT_SECONDS)
            except queue.Empty:
                with self._lock:
                    if jobs.empty():
                        self._jobs = None
                        return
                continue
            if item is None:
                return
            job, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(job(session))
            except Exception as exc:
                future.set_exception(exc)


remote_browser = RemoteBrowser()
