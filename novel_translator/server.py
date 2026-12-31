import argparse
import gzip
import hashlib
import json
import mimetypes
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from scraper import qidian_auth
from scraper.download_52shuku import download_range as download_52shuku_range
from scraper.download_69shuba import download_range as download_69shuba_range
from scraper.download_bookto import download_range as download_bookto_range, is_bookto_host
from scraper.download_novel543 import download_range as download_novel543_range
from scraper.download_qidian import download_range as download_qidian_range
from scraper.download_twkan import download_range as download_twkan_range
from scraper.download_uukanshu import download_range as download_uukanshu_range
from scraper.library import save_source_url

from . import revision, settings
from .bulk_translate import (
    abort_bulk_translation,
    append_bulk_feed_item,
    begin_bulk_feed,
    end_bulk_feed,
    get_bulk_state,
    public_bulk_state,
    start_bulk_translation,
)
from .chapters import (
    chapter_label,
    cover_path,
    delete_chapters,
    delete_novel,
    library_metadata,
    list_chapters,
    list_novels,
    novel_metadata,
    read_chapter,
    rebuild_chapter_manifest,
    safe_segment,
)
from .config import load_config, mask_key, public_config, save_config
from .codex_backend import (
    close_codex,
    codex_auth_state,
    codex_models,
    codex_remaining_usage,
    logout_codex,
    start_codex_login,
)
from .openrouter import codex_api_cost_estimates, openrouter_model_providers, openrouter_provider_costs
from .errors import AppError
from .epub import build_translated_epub
from .glossary import load_glossary, save_glossary
from .opds import (
    AUTH_REALM,
    BOOK_PREFIX,
    COVER_PREFIX,
    FEED_CONTENT_TYPE,
    FEED_PATH,
    build_opds_feed,
    novel_from_book_path,
    novel_from_cover_path,
    opds_authorized,
)
from .remote_browser import remote_browser
from .translation import populate_glossary_for_chapter, translate_chapter
from .usage import current_usage, reset_usage


scrape_lock = threading.Lock()
scrape_cancel = threading.Event()
scrape_state: dict[str, Any] = {
    "running": False,
    "stage": "idle",
    "current": 0,
    "total": 0,
    "message": "",
    "novel": "",
    "result": None,
    "error": "",
    "cancelling": False,
    "translate_mode": "",
    "translate_queued": 0,
}


class ScrapeCancelled(Exception):
    """Raised from a downloader's progress callback to stop between chapters."""

IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
COMPRESSIBLE_TYPES = ("application/json", "application/javascript", "text/", "image/svg+xml")
MIN_COMPRESS_BYTES = 1024
_gzip_cache: dict[Path, tuple[int, bytes]] = {}
_gzip_cache_lock = threading.Lock()


def downloader_for_url(url: str):
    host = urllib.parse.urlparse(url).netloc.lower()
    if host in {"52shuku.net", "www.52shuku.net"}:
        return download_52shuku_range
    if host in {"69shuba.com", "www.69shuba.com"}:
        return download_69shuba_range
    if is_bookto_host(host):
        return download_bookto_range
    if host in {"uukanshu.cc", "www.uukanshu.cc"}:
        return download_uukanshu_range
    if host in {"novel543.com", "www.novel543.com"}:
        return download_novel543_range
    if host in {"twkan.com", "www.twkan.com"}:
        return download_twkan_range
    if host in {"qidian.com", "www.qidian.com"}:
        return download_qidian_range
    raise AppError(
        "Supported scraper URLs are 52shuku.net, 69shuba.com, numbered Bookto domains, novel543.com, uukanshu.cc, twkan.com, and qidian.com."
    )


def existing_novel(novel: str) -> str:
    safe_novel = safe_segment(novel, "novel")
    if not (settings.OUTPUT_ROOT / safe_novel / "source").is_dir():
        raise AppError("Novel not found.", 404)
    return safe_novel


def int_field(data: dict[str, Any], key: str, default: int = 0) -> int:
    value = data.get(key, default)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise AppError(f"{key} must be a whole number.") from exc


class Handler(BaseHTTPRequestHandler):
    # Keep-alive saves a TCP (and, behind a proxy, TLS) handshake per request.
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.route("GET")

    def do_POST(self) -> None:
        self.route("POST")

    def do_DELETE(self) -> None:
        self.route("DELETE")

    def log_message(self, format: str, *args: Any) -> None:
        return

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        # The base class only closes on an exact "Connection: close"; clients
        # such as LuaSocket (KOReader) send "close, TE" and then wait for the
        # server to hang up, so honour the token anywhere in the list.
        tokens = {token.strip().lower() for token in self.headers.get("Connection", "").split(",")}
        if "close" in tokens:
            self.close_connection = True
        return True

    def route(self, method: str) -> None:
        self._body_read = False
        try:
            self.dispatch(method)
        finally:
            # Any write may change what open pages show.
            # Remote-browser input changes no app data and arrives constantly.
            if method != "GET" and not self.path.startswith("/api/browser/"):
                revision.bump()
            if not self._body_read:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length:
                    self.rfile.read(length)

    def dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == FEED_PATH or parsed.path.startswith(FEED_PATH + "/"):
                self.handle_opds(method, parsed.path)
                return
            if method == "GET" and not parsed.path.startswith("/api/"):
                self.serve_frontend(parsed.path)
                return
            if method == "GET" and parsed.path == "/api/revision":
                self.json({"revision": revision.current()})
                return
            if parsed.path == "/api/config":
                self.handle_config(method)
                return
            if parsed.path == "/api/usage":
                self.handle_usage(method)
                return
            if parsed.path == "/api/codex/auth":
                if method != "GET":
                    raise AppError("Method not allowed.", 405)
                self.json(codex_auth_state())
                return
            if parsed.path == "/api/codex/auth/login":
                if method != "POST":
                    raise AppError("Method not allowed.", 405)
                query = urllib.parse.parse_qs(parsed.query)
                self.json(start_codex_login(first(query, "device_code").lower() == "true"))
                return
            if parsed.path == "/api/codex/auth/logout":
                if method != "POST":
                    raise AppError("Method not allowed.", 405)
                self.json(logout_codex())
                return
            if method == "GET" and parsed.path == "/api/codex/models":
                query = urllib.parse.parse_qs(parsed.query)
                self.json(codex_models(first(query, "refresh").lower() == "true"))
                return
            if method == "GET" and parsed.path == "/api/codex/usage":
                query = urllib.parse.parse_qs(parsed.query)
                self.json(codex_remaining_usage(first(query, "refresh").lower() == "true"))
                return
            if method == "GET" and parsed.path == "/api/openrouter/providers":
                query = urllib.parse.parse_qs(parsed.query)
                config = load_config()
                self.json(openrouter_model_providers(first(query, "model"), config["openrouter_api_key"]))
                return
            if method == "GET" and parsed.path == "/api/openrouter/provider-costs":
                query = urllib.parse.parse_qs(parsed.query)
                config = load_config()
                self.json(openrouter_provider_costs(first(query, "model"), config["openrouter_api_key"]))
                return
            if method == "GET" and parsed.path == "/api/novels":
                self.json(list_novels())
                return
            if method == "GET" and parsed.path == "/api/novels/metadata":
                self.json(library_metadata())
                return
            if parsed.path == "/api/novel":
                query = urllib.parse.parse_qs(parsed.query)
                if method == "GET":
                    self.json(novel_metadata(first(query, "novel")))
                    return
                if method == "DELETE":
                    self.json(delete_novel(first(query, "novel")))
                    return
                raise AppError("Method not allowed.", 405)
            if method == "POST" and parsed.path == "/api/novel/source":
                self.handle_novel_source()
                return
            if method == "GET" and parsed.path == "/api/cover":
                query = urllib.parse.parse_qs(parsed.query)
                path = cover_path(first(query, "novel"))
                if path is None:
                    raise AppError("Cover not found.", 404)
                self.static_file(path, IMMUTABLE_CACHE if first(query, "v") else None)
                return
            if method == "GET" and parsed.path == "/api/export/epub":
                query = urllib.parse.parse_qs(parsed.query)
                raw, filename = build_translated_epub(first(query, "novel"))
                self.download(
                    raw,
                    filename,
                    "application/epub+zip",
                )
                return
            if method == "GET" and parsed.path == "/api/chapters":
                query = urllib.parse.parse_qs(parsed.query)
                self.json(list_chapters(first(query, "novel")))
                return
            if parsed.path == "/api/scrape":
                self.handle_scrape(method)
                return
            if method == "POST" and parsed.path == "/api/scrape/cancel":
                self.handle_scrape_cancel()
                return
            if parsed.path == "/api/qidian-auth":
                self.handle_qidian_auth(method)
                return
            if method == "GET" and parsed.path == "/api/browser/frame":
                self.handle_browser_frame()
                return
            if method == "POST" and parsed.path == "/api/browser/events":
                events = self.body_json().get("events", [])
                if not isinstance(events, list):
                    raise AppError("events must be a list.")
                self.json(remote_browser.call(lambda session: session.handle_events(events)))
                return
            if parsed.path == "/api/chapter":
                query = urllib.parse.parse_qs(parsed.query)
                if method == "GET":
                    self.json(read_chapter(first(query, "novel"), first(query, "file")))
                    return
                if method == "DELETE":
                    self.json(delete_chapters(first(query, "novel"), query.get("file", [])))
                    return
                raise AppError("Method not allowed.", 405)
            if parsed.path == "/api/glossary":
                query = urllib.parse.parse_qs(parsed.query)
                self.handle_glossary(method, first(query, "novel") if method == "GET" else "")
                return
            if method == "POST" and parsed.path == "/api/populate-glossary":
                data = self.body_json()
                self.json(
                    populate_glossary_for_chapter(
                        str(data.get("novel", "")), str(data.get("file", ""))
                    )
                )
                return
            if method == "POST" and parsed.path == "/api/translate":
                data = self.body_json()
                self.json(translate_chapter(str(data.get("novel", "")), str(data.get("file", ""))))
                return
            if method == "POST" and parsed.path == "/api/translate-only":
                data = self.body_json()
                self.json(
                    translate_chapter(
                        str(data.get("novel", "")),
                        str(data.get("file", "")),
                        populate_glossary=False,
                    )
                )
                return
            if parsed.path == "/api/bulk-translate":
                query = urllib.parse.parse_qs(parsed.query)
                self.handle_bulk_translate(
                    method,
                    first(query, "novel") if method == "GET" else "",
                )
                return
            if method == "POST" and parsed.path == "/api/bulk-translate/abort":
                data = self.body_json()
                self.json(
                    public_bulk_state(
                        abort_bulk_translation(str(data.get("novel", "")))
                    )
                )
                return
            raise AppError("Not found.", 404)
        except AppError as exc:
            self.json({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            # The browser went away mid-response; there is no one left to answer.
            return
        except Exception as exc:
            self.json({"error": f"Unexpected error: {exc}"}, 500)

    def handle_opds(self, method: str, path: str) -> None:
        if method != "GET":
            raise AppError("Method not allowed.", 405)
        if not opds_authorized(self.headers.get("Authorization")):
            raw = b"Authentication required."
            self.send_response(401)
            self.send_header("WWW-Authenticate", f'Basic realm="{AUTH_REALM}", charset="UTF-8"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path in {FEED_PATH, FEED_PATH + "/"}:
            self.send_body(build_opds_feed(), FEED_CONTENT_TYPE)
            return
        if path.startswith(BOOK_PREFIX):
            raw, filename = build_translated_epub(novel_from_book_path(path))
            self.download(raw, filename, "application/epub+zip")
            return
        if path.startswith(COVER_PREFIX):
            cover = cover_path(novel_from_cover_path(path))
            if cover is None:
                raise AppError("Cover not found.", 404)
            self.static_file(cover, IMMUTABLE_CACHE)
            return
        raise AppError("Not found.", 404)

    def handle_config(self, method: str) -> None:
        if method == "GET":
            self.json(public_config())
            return
        if method != "POST":
            raise AppError("Method not allowed.", 405)
        data = self.body_json()
        if data.get("keep_existing_key"):
            current = load_config()
            data["openrouter_api_key"] = current["openrouter_api_key"]
        if data.get("keep_existing_openrouter_key"):
            data["openrouter_api_key"] = load_config()["openrouter_api_key"]
        saved = save_config(data)
        self.json(
            {
                "has_openrouter_api_key": bool(saved["openrouter_api_key"]),
                "openrouter_api_key_mask": mask_key(saved["openrouter_api_key"]),
                "translation_backend": saved["translation_backend"],
                "glossary_backend": saved["glossary_backend"],
                "translation_reasoning_effort": saved["translation_reasoning_effort"],
                "glossary_reasoning_effort": saved["glossary_reasoning_effort"],
                "translation_service_tier": saved["translation_service_tier"],
                "glossary_service_tier": saved["glossary_service_tier"],
                "codex_fast_mode": saved["codex_fast_mode"],
                "codex_wait_for_limit_reset": saved["codex_wait_for_limit_reset"],
                "codex_translation_model": saved["codex_translation_model"],
                "codex_glossary_model": saved["codex_glossary_model"],
                "translation_model": saved["translation_model"],
                "translation_provider": saved["translation_provider"],
                "glossary_model": saved["glossary_model"],
                "glossary_provider": saved["glossary_provider"],
                "glossary_strategy": saved["glossary_strategy"],
                "translation_concurrency": saved["translation_concurrency"],
                "added_models": saved["added_models"],
            }
        )

    def handle_glossary(self, method: str, novel: str) -> None:
        if method == "GET":
            self.json(load_glossary(novel))
            return
        if method != "POST":
            raise AppError("Method not allowed.", 405)
        data = self.body_json()
        if not novel:
            novel = str(data.get("novel", ""))
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise AppError("entries must be a list.")
        self.json(save_glossary(entries, novel))

    def handle_usage(self, method: str) -> None:
        if method == "GET":
            usage = current_usage()
        elif method == "POST":
            usage = reset_usage()
        else:
            raise AppError("Method not allowed.", 405)
        usage["codex_api_estimates"] = codex_api_cost_estimates(usage["by_model"])
        self.json(usage)

    def handle_bulk_translate(self, method: str, novel: str) -> None:
        if method == "GET":
            self.json(public_bulk_state(get_bulk_state(novel)))
            return
        if method != "POST":
            raise AppError("Method not allowed.", 405)
        data = self.body_json()
        if not novel:
            novel = str(data.get("novel", ""))
        items = data.get("items", [])
        if not isinstance(items, list):
            raise AppError("items must be a list.")
        self.json(public_bulk_state(start_bulk_translation(novel, items)))

    def handle_qidian_auth(self, method: str) -> None:
        if method == "GET":
            self.json(qidian_auth.get_state())
            return
        if method != "POST":
            raise AppError("Method not allowed.", 405)
        data = self.body_json()
        action = str(data.get("action", ""))
        if action == "set_cookies":
            cookie_str = str(data.get("cookies", "")).strip()
            if not cookie_str:
                raise AppError("cookies string is required.")
            try:
                self.json(qidian_auth.set_cookies_from_string(cookie_str))
            except ValueError as exc:
                raise AppError(str(exc)) from exc
        elif action == "logout":
            self.json(qidian_auth.clear_login())
        else:
            raise AppError("action must be 'set_cookies' or 'logout'.")

    def handle_browser_frame(self) -> None:
        image, state = remote_browser.call(lambda session: session.frame())
        etag = f'"{hashlib.sha1(image).hexdigest()}"'
        unchanged = self.headers.get("If-None-Match") == etag
        self.send_response(304 if unchanged else 200)
        self.send_header("ETag", etag)
        # json.dumps escapes non-ASCII, so page titles are safe in a header.
        self.send_header("X-Browser-State", json.dumps(state))
        self.no_cache_headers()
        if unchanged:
            self.end_headers()
            return
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(image)))
        self.end_headers()
        self.wfile.write(image)

    def handle_scrape(self, method: str) -> None:
        if method == "GET":
            with scrape_lock:
                self.json(dict(scrape_state))
            return
        if method != "POST":
            raise AppError("Method not allowed.", 405)

        data = self.body_json()
        url = str(data.get("url", "")).strip()
        try:
            start = int(data.get("start", 0))
            end = int(data.get("end", 0))
        except (TypeError, ValueError) as exc:
            raise AppError("start and end must be chapter numbers.") from exc
        if not url:
            raise AppError("url is required.")
        if start < 1 or end < start:
            raise AppError("Invalid chapter range: start must be >= 1 and end must be >= start.")
        # Optionally download into an existing book, e.g. after switching its
        # source; book chapter = source chapter + chapter_offset.
        novel = str(data.get("novel", "") or "").strip()
        novel = existing_novel(novel) if novel else None
        chapter_offset = int_field(data, "chapter_offset")
        if start + chapter_offset < 1:
            raise AppError("Chapter offset would number chapters below 1.")
        downloader = downloader_for_url(url)
        # Optionally translate each chapter as soon as it is saved, with the
        # same modes as bulk translation: glossary + translation, or
        # translation only.
        translate_mode = str(data.get("translate_mode", "") or "").strip()
        if translate_mode not in {"", "full", "only"}:
            raise AppError("translate_mode must be 'full' or 'only'.")

        with scrape_lock:
            if scrape_state["running"]:
                raise AppError("A scrape is already running.", 409)
            scrape_state.update(
                {
                    "running": True,
                    "stage": "queued",
                    "current": 0,
                    "total": max(0, end - start + 1),
                    "message": "Starting scrape...",
                    "novel": novel or "",
                    "result": None,
                    "error": "",
                    "cancelling": False,
                    "translate_mode": translate_mode,
                    "translate_queued": 0,
                }
            )
            scrape_cancel.clear()

        # The novel whose bulk queue this download feeds, once its name is known.
        fed_novel: list[str] = []

        def feed_translation(progress: dict[str, object]) -> None:
            progress_novel = str(progress.get("novel") or "")
            if not translate_mode or not progress_novel:
                return
            if not fed_novel:
                begin_bulk_feed(progress_novel)
                fed_novel.append(progress_novel)
            saved_file = str(progress.get("saved_file") or "")
            if not saved_file:
                return
            if append_bulk_feed_item(
                fed_novel[0], saved_file, chapter_label(saved_file), translate_mode
            ):
                with scrape_lock:
                    scrape_state["translate_queued"] = int(scrape_state.get("translate_queued") or 0) + 1

        def update_progress(progress: dict[str, object]) -> None:
            with scrape_lock:
                scrape_state.update(
                    {key: value for key, value in progress.items() if key != "saved_file"}
                )
                scrape_state["running"] = True
                scrape_state["error"] = ""
            feed_translation(progress)
            revision.bump()
            # Every downloader reports progress before and after each chapter,
            # so a requested cancel takes effect here, once the count is current.
            if scrape_cancel.is_set():
                raise ScrapeCancelled()

        def worker() -> None:
            try:
                result = downloader(
                    url,
                    start,
                    end,
                    settings.OUTPUT_ROOT,
                    update_progress,
                    novel=novel,
                    chapter_offset=chapter_offset,
                )
                rebuild_chapter_manifest(result["novel"])
                with scrape_lock:
                    scrape_state.update(
                        {
                            "running": False,
                            "stage": "done",
                            "current": result["chapter_count"],
                            "total": result["chapter_count"],
                            "message": f"Downloaded {result['chapter_count']} chapters for {result['novel']}.",
                            "novel": result["novel"],
                            "result": result,
                            "error": "",
                            "cancelling": False,
                        }
                    )
            except ScrapeCancelled:
                with scrape_lock:
                    saved_novel = str(scrape_state.get("novel") or "")
                    saved = int(scrape_state.get("current") or 0)
                if saved_novel:
                    try:
                        rebuild_chapter_manifest(saved_novel)
                    except AppError:
                        pass
                with scrape_lock:
                    scrape_state.update(
                        {
                            "running": False,
                            "stage": "cancelled",
                            "message": f"Download cancelled. {saved} {'chapter was' if saved == 1 else 'chapters were'} saved.",
                            "result": None,
                            "error": "",
                            "cancelling": False,
                        }
                    )
            except Exception as exc:
                with scrape_lock:
                    scrape_state.update(
                        {
                            "running": False,
                            "stage": "failed",
                            "message": f"Scrape failed: {exc}",
                            "result": None,
                            "error": str(exc),
                            "cancelling": False,
                        }
                    )
            finally:
                if fed_novel:
                    end_bulk_feed(fed_novel[0])
                revision.bump()

        threading.Thread(target=worker, daemon=True).start()
        with scrape_lock:
            self.json(dict(scrape_state))

    def handle_scrape_cancel(self) -> None:
        with scrape_lock:
            if scrape_state["running"]:
                scrape_cancel.set()
                scrape_state["cancelling"] = True
                scrape_state["message"] = "Cancelling after the current chapter..."
            self.json(dict(scrape_state))

    def handle_novel_source(self) -> None:
        data = self.body_json()
        novel = existing_novel(str(data.get("novel", "")))
        url = str(data.get("url", "")).strip()
        if not url:
            raise AppError("url is required.")
        downloader_for_url(url)
        chapter_offset = int_field(data, "chapter_offset")
        since_chapter = int_field(data, "since_chapter", 1)
        if since_chapter < 1 or since_chapter - chapter_offset < 1:
            raise AppError("The new source must start at chapter 1 or later.")
        save_source_url(
            settings.OUTPUT_ROOT / novel / "source",
            novel,
            url,
            chapter_offset,
            since_chapter=since_chapter,
        )
        self.json(novel_metadata(novel))

    def body_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        self._body_read = True
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AppError("Request body must be valid JSON.") from exc
        if not isinstance(data, dict):
            raise AppError("Request body must be a JSON object.")
        return data

    def json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if self.command == "GET" and status == 200:
            # Pages re-poll lists like chapters and the library whenever
            # anything changes; let the browser revalidate and skip the body
            # when this particular response is the same as last time.
            etag = f'"{hashlib.sha1(raw).hexdigest()}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Vary", "Accept-Encoding")
                self.end_headers()
                return
            self.send_body(raw, "application/json; charset=utf-8", cache_control="no-cache", etag=etag)
            return
        self.send_body(raw, "application/json; charset=utf-8", status=status)

    def accepts_gzip(self) -> bool:
        return "gzip" in self.headers.get("Accept-Encoding", "")

    def send_body(
        self,
        raw: bytes,
        content_type: str,
        *,
        status: int = 200,
        cache_control: str | None = None,
        gzipped: bytes | None = None,
        etag: str | None = None,
    ) -> None:
        compress = (
            content_type.startswith(COMPRESSIBLE_TYPES)
            and len(raw) >= MIN_COMPRESS_BYTES
            and self.accepts_gzip()
        )
        if compress:
            raw = gzipped if gzipped is not None else gzip.compress(raw, compresslevel=5)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if compress:
            self.send_header("Content-Encoding", "gzip")
        if content_type.startswith(COMPRESSIBLE_TYPES):
            self.send_header("Vary", "Accept-Encoding")
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        else:
            self.no_cache_headers()
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def serve_frontend(self, path: str) -> None:
        if not settings.FRONTEND_DIST.exists():
            raise AppError("Frontend build not found. Run npm run build in frontend.", 500)
        relative = path.lstrip("/") or "index.html"
        target = settings.FRONTEND_DIST / relative
        if not target.exists() or not target.is_file():
            target = settings.FRONTEND_DIST / "index.html"
        if not target.resolve().is_relative_to(settings.FRONTEND_DIST.resolve()):
            raise AppError("Not found.", 404)
        # Vite fingerprints everything under assets/, so it never changes in place.
        hashed = relative.startswith("assets/") and target.name != "index.html"
        self.static_file(target, IMMUTABLE_CACHE if hashed else None, cache_gzip=hashed)

    def static_file(self, path: Path, cache_control: str | None = None, cache_gzip: bool = False) -> None:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type in {"application/javascript", "text/javascript", "text/css", "text/html"}:
            content_type += "; charset=utf-8"
        raw = path.read_bytes()
        gzipped = None
        if cache_gzip and self.accepts_gzip() and content_type.startswith(COMPRESSIBLE_TYPES):
            gzipped = cached_gzip(path, raw)
        self.send_body(raw, content_type, cache_control=cache_control, gzipped=gzipped)

    def download(self, raw: bytes, filename: str, content_type: str) -> None:
        encoded = urllib.parse.quote(filename)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{encoded}",
        )
        self.no_cache_headers()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def no_cache_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")


def cached_gzip(path: Path, raw: bytes) -> bytes:
    mtime = path.stat().st_mtime_ns
    with _gzip_cache_lock:
        cached = _gzip_cache.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
    compressed = gzip.compress(raw, compresslevel=9)
    with _gzip_cache_lock:
        _gzip_cache[path] = (mtime, compressed)
    return compressed


def first(query: dict[str, list[str]], key: str) -> str:
    values = query.get(key)
    return values[0] if values else ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local novel translator app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    run_server(args.host, args.port)


def run_server(host: str, port: int) -> None:
    settings.TRANSLATED_ROOT.mkdir(exist_ok=True)
    instance_lock = acquire_server_lock(port)
    server = None
    try:
        server = ThreadingHTTPServer((host, port), Handler)
        print(f"Novel Translator running at http://{host}:{port}")
        server.serve_forever()
    finally:
        if server is not None:
            server.server_close()
        close_codex()
        remote_browser.close()
        release_server_lock(instance_lock)


def acquire_server_lock(port: int):
    path = settings.DATA_ROOT / f".server-{port}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if path.stat().st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise OSError(f"Another Novel Translator instance is already using port {port}.") from None
    return handle


def release_server_lock(handle) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
