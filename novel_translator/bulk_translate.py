from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import time
from threading import Condition, Event, Lock, Thread, current_thread
from typing import Any, Callable

from . import settings
from .chapters import source_path
from .config import (
    load_config,
    safe_file_stem,
    translation_concurrency_for_config,
    translation_concurrency_limit,
)
from .activity_log import log_activity
from .codex_backend import wait_out_codex_usage_limit
from .errors import AppError
from .glossary import glossary_path, load_glossary, merge_glossary_entries
from .glossary_strategy import (
    ROLLING_GLOSSARY_REFRESH_INTERVAL,
    finish_rolling_glossary_chapter,
    normalize_rolling_glossary_state,
    prepare_rolling_glossary_prompt,
)
from .json_store import read_json, write_json
from .novel_activity import begin_novel_work, end_novel_work, novel_work
from .novel_names import (
    ensure_translated_description,
    ensure_translated_novel_name,
    needs_translated_description,
    needs_translated_novel_name,
)
from .translation import translate_chapter

ALLOWED_BULK_STATUSES = {"pending", "translating", "done", "failed", "aborted"}
ALLOWED_BULK_MODES = {"full", "only", "name"}
# What a translating chapter is doing: its glossary step, waiting with its
# glossary ready for a translation slot, sending its translation request, or
# holding a request until a used-up Codex usage window resets.
ALLOWED_BULK_PHASES = {"glossary", "waiting", "translating", "limit"}
NOVEL_NAME_TRANSLATION_FILENAME = "__novel_name__"
BULK_TRANSLATION_ABORTED_MESSAGE = "Bulk translation aborted."

_bulk_lock = Lock()
_bulk_workers: dict[str, Thread] = {}
_bulk_abort_events: dict[str, Event] = {}
# Novels with a download still adding chapters to their queue. A worker with
# nothing left to do waits for more chapters instead of stopping while its
# novel has a feed.
_bulk_feeds: dict[str, int] = {}


def bulk_state_path(novel: str):
    return settings.DATA_ROOT / "bulk" / f"{safe_file_stem(novel)}.json"


def empty_bulk_state(novel: str) -> dict[str, Any]:
    return {"novel": novel, "running": False, "aborted": False, "items": []}


def limit_resume_at(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return int(value)


def public_bulk_state(state: dict[str, Any]) -> dict[str, Any]:
    public = {key: value for key, value in state.items() if key != "rolling_glossary"}
    public["following"] = bool(_bulk_feeds.get(str(state.get("novel", ""))))
    return public


def flush_pending_glossary_updates(
    novel: str, pending_updates: list[dict[str, Any]]
) -> None:
    if not pending_updates:
        return
    merged = merge_glossary_entries(load_glossary(novel), pending_updates)
    write_json(glossary_path(novel), merged)
    pending_updates.clear()


def normalize_bulk_item(item: dict[str, Any]) -> dict[str, str]:
    filename = str(item.get("filename", "")).strip()
    if not filename:
        raise AppError("Bulk translation items require filename.")
    title = str(item.get("title", "")).strip() or filename
    status = str(item.get("status", "pending")).strip() or "pending"
    if status not in ALLOWED_BULK_STATUSES:
        raise AppError("Invalid bulk translation status.", 500)
    message = str(item.get("message", "")).strip()
    mode = str(item.get("mode", "full")).strip() or "full"
    if mode not in ALLOWED_BULK_MODES:
        raise AppError("Invalid bulk translation mode.", 500)
    normalized = {"filename": filename, "title": title, "status": status, "mode": mode}
    if message:
        normalized["message"] = message
    phase = str(item.get("phase", "")).strip()
    if status == "translating" and phase in ALLOWED_BULK_PHASES:
        normalized["phase"] = phase
    return normalized


def load_bulk_state(novel: str) -> dict[str, Any]:
    safe_novel = novel.strip()
    if not safe_novel:
        return empty_bulk_state("")
    raw = read_json(bulk_state_path(safe_novel), empty_bulk_state(safe_novel))
    if not isinstance(raw, dict):
        raise AppError("Bulk translation state must be a JSON object.", 500)
    items = raw.get("items", [])
    if not isinstance(items, list):
        raise AppError("Bulk translation items must be a list.", 500)
    running = bool(raw.get("running", False))
    aborted = bool(raw.get("aborted", False))
    state = {
        "novel": safe_novel,
        "running": running,
        "aborted": aborted,
        "items": [normalize_bulk_item(item) for item in items if isinstance(item, dict)],
    }
    resume_at = limit_resume_at(raw.get("limit_resume_at"))
    if resume_at is not None:
        state["limit_resume_at"] = resume_at
    rolling_glossary = normalize_rolling_glossary_state(raw.get("rolling_glossary"))
    if rolling_glossary is not None:
        state["rolling_glossary"] = rolling_glossary
    return state


def save_bulk_state(novel: str, state: dict[str, Any]) -> dict[str, Any]:
    normalized = {
        "novel": novel,
        "running": bool(state.get("running", False)),
        "aborted": bool(state.get("aborted", False)),
        "items": [
            normalize_bulk_item(item)
            for item in state.get("items", [])
            if isinstance(item, dict)
        ],
    }
    resume_at = limit_resume_at(state.get("limit_resume_at"))
    if resume_at is not None and any(
        item.get("phase") == "limit" for item in normalized["items"]
    ):
        normalized["limit_resume_at"] = resume_at
    rolling_glossary = normalize_rolling_glossary_state(state.get("rolling_glossary"))
    if rolling_glossary is not None:
        normalized["rolling_glossary"] = rolling_glossary
    write_json(bulk_state_path(novel), normalized)
    return normalized


@novel_work
def get_bulk_state(novel: str) -> dict[str, Any]:
    with _bulk_lock:
        state = load_bulk_state(novel)
        if _should_resume(state, novel):
            state = _prepare_state_for_resume(state)
            save_bulk_state(novel, state)
            _start_worker(novel)
            state["running"] = True
            save_bulk_state(novel, state)
        return state


def queued_chapters(novel: str) -> set[str]:
    """Chapters an active bulk translation has yet to finish."""
    with _bulk_lock:
        state = load_bulk_state(novel)
        worker = _bulk_workers.get(novel)
        worker_running = worker is not None and worker.is_alive()
    if state.get("aborted", False):
        # After a failure, chapters already sent keep translating and will save,
        # so they stay busy until the worker has finished them.
        busy_statuses = {"translating"} if worker_running else set()
    else:
        busy_statuses = {"pending", "translating"}
    return {
        item["filename"]
        for item in state["items"]
        if item["mode"] != "name" and item["status"] in busy_statuses
    }


def needs_book_details_translation(novel: str, include_description: bool = True) -> bool:
    return needs_translated_novel_name(novel) or (
        include_description and needs_translated_description(novel)
    )


@novel_work
def enqueue_novel_name_translation(novel: str, include_description: bool = False) -> dict[str, Any]:
    """Queue the book's title, and its synopsis if asked, for translation.

    The library lists every book, so it queues titles only; opening a book
    also queues its synopsis, so they are not all translated at once.
    """
    safe_novel = novel.strip()
    if not safe_novel:
        return empty_bulk_state("")
    with _bulk_lock:
        state = load_bulk_state(safe_novel)
        if not needs_book_details_translation(safe_novel, include_description):
            return state
        # A finished title job is redone when a synopsis arrives later.
        state["items"] = [
            item
            for item in state["items"]
            if not (
                item["mode"] == "name"
                and item["filename"] == NOVEL_NAME_TRANSLATION_FILENAME
                and item["status"] == "done"
            )
        ]
        existing = next(
            (
                item
                for item in state["items"]
                if item["mode"] == "name"
                and item["filename"] == NOVEL_NAME_TRANSLATION_FILENAME
                and item["status"] in {"pending", "translating"}
            ),
            None,
        )
        if existing:
            if _should_resume(state, safe_novel):
                state = _prepare_state_for_resume(state)
                save_bulk_state(safe_novel, state)
                _start_worker(safe_novel)
                state["running"] = True
                save_bulk_state(safe_novel, state)
            return state

        state["items"] = [
            {
                "filename": NOVEL_NAME_TRANSLATION_FILENAME,
                "title": "Book details",
                "status": "pending",
                "mode": "name",
                "message": "Queued for title and synopsis translation",
            },
            *state["items"],
        ]
        state["running"] = True
        save_bulk_state(safe_novel, state)
        if not _is_worker_alive(safe_novel):
            _start_worker(safe_novel)
        return state


@novel_work
def start_bulk_translation(novel: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    safe_novel = novel.strip()
    if not safe_novel:
        raise AppError("Novel is required.")
    normalized_items = [normalize_bulk_item(item) for item in items if isinstance(item, dict)]
    if not normalized_items:
        raise AppError("Select at least one chapter for bulk translation.")
    with _bulk_lock:
        if _is_worker_alive(safe_novel):
            raise AppError("Bulk translation is already running.", 409)
        state = save_bulk_state(
            safe_novel,
            {"novel": safe_novel, "running": True, "items": normalized_items},
        )
        _start_worker(safe_novel)
        return state


@novel_work
def abort_bulk_translation(novel: str) -> dict[str, Any]:
    safe_novel = novel.strip()
    if not safe_novel:
        return empty_bulk_state("")
    with _bulk_lock:
        abort_event = _bulk_abort_events.get(safe_novel)
        if abort_event is not None:
            abort_event.set()
        state = load_bulk_state(safe_novel)
        state["running"] = False
        state["aborted"] = True
        save_bulk_state(safe_novel, state)
        return state


@novel_work
def begin_bulk_feed(novel: str) -> dict[str, Any]:
    """Start translating chapters as a download saves them.

    Chapters arrive through append_bulk_feed_item. A running bulk translation
    for the novel takes them at the end of its queue; otherwise a new one
    starts and waits for the first chapter.
    """
    safe_novel = novel.strip()
    if not safe_novel:
        raise AppError("Novel is required.")
    with _bulk_lock:
        _bulk_feeds[safe_novel] = _bulk_feeds.get(safe_novel, 0) + 1
        if _is_worker_alive(safe_novel):
            state = load_bulk_state(safe_novel)
            if state.get("aborted", False):
                state["aborted"] = False
                state["running"] = True
                save_bulk_state(safe_novel, state)
            return state
        state = save_bulk_state(
            safe_novel, {"novel": safe_novel, "running": True, "items": []}
        )
        _start_worker(safe_novel)
        log_activity("bulk_feed_started", novel=safe_novel)
        return state


@novel_work
def append_bulk_feed_item(novel: str, filename: str, title: str, mode: str) -> bool:
    """Queue a chapter a download just saved. False once the queue was aborted."""
    safe_novel = novel.strip()
    item = normalize_bulk_item({"filename": filename, "title": title, "mode": mode})
    if item["mode"] == "name":
        raise AppError("Downloaded chapters cannot use the title mode.")
    item["message"] = "Downloaded, queued for translation"
    with _bulk_lock:
        state = load_bulk_state(safe_novel)
        abort_event = _bulk_abort_events.get(safe_novel)
        if state.get("aborted", False) or (abort_event is not None and abort_event.is_set()):
            return False
        existing = next(
            (entry for entry in state["items"] if entry["filename"] == item["filename"]),
            None,
        )
        if existing is not None and existing["status"] in {"pending", "translating"}:
            return True
        state["items"] = [
            entry for entry in state["items"] if entry["filename"] != item["filename"]
        ]
        state["items"].append(item)
        state["running"] = True
        save_bulk_state(safe_novel, state)
        if not _is_worker_alive(safe_novel):
            _start_worker(safe_novel)
        return True


def end_bulk_feed(novel: str) -> None:
    """The download stopped; the queue finishes the chapters it already has."""
    safe_novel = novel.strip()
    with _bulk_lock:
        remaining = _bulk_feeds.get(safe_novel, 0) - 1
        if remaining > 0:
            _bulk_feeds[safe_novel] = remaining
        else:
            _bulk_feeds.pop(safe_novel, None)


def is_bulk_translation_aborted(novel: str) -> bool:
    safe_novel = novel.strip()
    if not safe_novel:
        return False
    with _bulk_lock:
        return bool(load_bulk_state(safe_novel).get("aborted", False))


def _prepare_state_for_resume(state: dict[str, Any]) -> dict[str, Any]:
    state = {key: value for key, value in state.items() if key != "limit_resume_at"}
    return {
        **state,
        "running": True,
        "items": [
            {
                **item,
                "status": "pending" if item["status"] == "translating" else item["status"],
                "message": "Queued" if item["status"] == "translating" else item.get("message", ""),
            }
            for item in state["items"]
        ],
    }


def _should_resume(state: dict[str, Any], novel: str) -> bool:
    if state.get("aborted", False):
        return False
    if _is_worker_alive(novel):
        return False
    return any(item["status"] in {"pending", "translating"} for item in state["items"])


def _is_worker_alive(novel: str) -> bool:
    worker = _bulk_workers.get(novel)
    abort_event = _bulk_abort_events.get(novel)
    return bool(worker and worker.is_alive() and abort_event and not abort_event.is_set())


def _start_worker(novel: str) -> None:
    abort_event = Event()

    def run() -> None:
        try:
            _process_bulk_translation_queue(novel, abort_event)
        finally:
            end_novel_work(novel)

    worker = Thread(
        target=run,
        daemon=True,
    )
    _bulk_workers[novel] = worker
    _bulk_abort_events[novel] = abort_event
    begin_novel_work(novel)
    try:
        worker.start()
    except Exception:
        end_novel_work(novel)
        raise


def _glossary_ready_signal() -> tuple[
    Event, list[list[dict[str, Any]]], Callable[[list[dict[str, Any]]], None]
]:
    """A per-chapter event set once that chapter's translation glossary is settled."""
    ready = Event()
    ready_glossary: list[list[dict[str, Any]]] = []

    def on_glossary_ready(glossary: list[dict[str, Any]]) -> None:
        ready_glossary.append(glossary)
        ready.set()

    return ready, ready_glossary, on_glossary_ready


BULK_WORKER_THREADS = 256


def _process_bulk_translation_queue(novel: str, abort_event: Event) -> None:
    """Run a novel's bulk queue as a pipeline.

    Glossary steps stay strictly sequential, in queue order: chapter N+1's
    glossary prompt is only built once chapter N's glossary is merged. Each
    chapter's translation request then keeps running in the background while
    the next chapter's glossary step starts, so every request is the same as
    a sequential run.

    translation_concurrency caps the translation requests running at once;
    0 means no cap, so every chapter translates as soon as its glossary step
    is done and glossary steps never wait for translations.
    One more chapter may run its glossary step ahead and then wait, glossary
    ready, for a translation slot, so a finished translation is replaced at
    once and the next glossary step starts. A glossary step also never runs
    more than translation_concurrency chapters past the oldest unfinished
    chapter, so a chapter that later fails has few glossary steps ahead of it.
    """
    pending_existing_glossary_updates: list[dict[str, Any]] = []
    in_flight: dict[Future[None], dict[str, str]] = {}
    stop_dispatch = False
    translation_slots = Condition()
    translations_running = 0
    executor = ThreadPoolExecutor(
        # Threads start only as chapters need them, so this ceiling costs
        # nothing; it is high enough for the no-limit setting. Past it a
        # chapter waits for a thread instead of failing.
        max_workers=BULK_WORKER_THREADS,
        thread_name_prefix=f"bulk-translate-{safe_file_stem(novel)}",
    )

    def still_owner() -> bool:
        return _bulk_abort_events.get(novel) is abort_event

    def reap(futures: set[Future[None]]) -> None:
        nonlocal stop_dispatch
        for future in futures:
            item = in_flight.pop(future)
            exc = future.exception()
            with _bulk_lock:
                if not still_owner():
                    stop_dispatch = True
                    continue
                state = load_bulk_state(novel)
                for state_item in state["items"]:
                    if state_item["filename"] != item["filename"]:
                        continue
                    if exc is None:
                        state_item["status"] = "done"
                        state_item["message"] = "Saved"
                    elif (
                        isinstance(exc, AppError)
                        and str(exc) == BULK_TRANSLATION_ABORTED_MESSAGE
                    ):
                        log_activity("chapter_aborted", novel=novel, chapter=item["filename"])
                        state_item["status"] = "aborted"
                        state_item["message"] = "Aborted by user"
                    else:
                        state_item["status"] = "failed"
                        state_item["message"] = str(exc)
                    break
                if exc is not None:
                    state["aborted"] = True
                    stop_dispatch = True
                save_bulk_state(novel, state)

    def reap_finished() -> None:
        reap({future for future in in_flight if future.done()})

    def acquire_translation_slot(blocking: bool = True) -> bool:
        nonlocal translations_running
        with translation_slots:
            while translations_running >= translation_concurrency_limit(load_config()):
                if not blocking:
                    return False
                if abort_event.is_set():
                    raise AppError(BULK_TRANSLATION_ABORTED_MESSAGE, 409)
                # Time out now and then so a changed setting takes effect.
                translation_slots.wait(0.5)
            translations_running += 1
            return True

    def set_item_phase(filename: str, phase: str, message: str) -> None:
        with _bulk_lock:
            if not still_owner():
                return
            state = load_bulk_state(novel)
            for item in state["items"]:
                if item["filename"] == filename and item["status"] == "translating":
                    item["phase"] = phase
                    item["message"] = message
                    save_bulk_state(novel, state)
                    return

    def release_translation_slot() -> None:
        nonlocal translations_running
        with translation_slots:
            translations_running -= 1
            translation_slots.notify_all()

    def claim_next_chapter(
        state: dict[str, Any], position: int, current: dict[str, str], limit: float
    ) -> bool:
        """Mark the next pending chapter as translating; True when the window is full."""
        # Chapters in flight are the translation slots plus one chapter
        # ahead, and the next chapter may start at most limit places
        # after the oldest unfinished one.
        in_flight_names = {item["filename"] for item in in_flight.values()}
        oldest = min(
            (
                index
                for index, item in enumerate(state["items"])
                if item["filename"] in in_flight_names
            ),
            default=position,
        )
        if position - oldest > limit or len(in_flight) > limit:
            return True
        for item in state["items"]:
            if item["filename"] == current["filename"]:
                item["status"] = "translating"
                if current["mode"] == "name":
                    item["phase"] = "translating"
                    item["message"] = "Translating title and synopsis..."
                elif current["mode"] == "full":
                    item["phase"] = "glossary"
                    item["message"] = "Populating glossary and translating..."
                else:
                    item["phase"] = "translating"
                    item["message"] = "Translating with current glossary..."
                break
        save_bulk_state(novel, state)
        return False

    def run_item(
        item: dict[str, str],
        rolling_prompt: list[dict[str, Any]] | None,
        on_glossary_ready: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        holds_slot = False

        def take_slot() -> None:
            nonlocal holds_slot
            acquire_translation_slot()
            holds_slot = True

        def glossary_ready_then_wait_for_slot(glossary: list[dict[str, Any]]) -> None:
            nonlocal holds_slot
            on_glossary_ready(glossary)
            # This thread alone writes the chapter's message from here on, so a
            # slot taken at once never shows as waiting.
            if not acquire_translation_slot(blocking=False):
                set_item_phase(
                    item["filename"], "waiting", "Glossary ready, waiting for a translation slot..."
                )
                acquire_translation_slot()
            holds_slot = True
            set_item_phase(item["filename"], "translating", "Translating...")

        def wait_for_limit(resume_at: float) -> None:
            nonlocal phase_before_limit
            with _bulk_lock:
                if not still_owner():
                    return
                state = load_bulk_state(novel)
                for state_item in state["items"]:
                    if state_item["filename"] != item["filename"]:
                        continue
                    if state_item["status"] != "translating":
                        return
                    if state_item.get("phase") != "limit":
                        phase_before_limit = (
                            state_item.get("phase", "translating"),
                            state_item.get("message", ""),
                        )
                    state_item["phase"] = "limit"
                    state_item["message"] = "Waiting for the Codex usage limit to reset..."
                    break
                state["limit_resume_at"] = int(resume_at)
                save_bulk_state(novel, state)

        def resume_after_limit() -> None:
            if phase_before_limit is not None:
                set_item_phase(item["filename"], *phase_before_limit)

        def translate_item() -> None:
            if item["mode"] == "name":
                take_slot()
                ensure_translated_novel_name(novel, should_abort=abort_event.is_set)
                if needs_translated_novel_name(novel):
                    raise AppError("Translation backend did not return a translated title.")
                ensure_translated_description(novel, should_abort=abort_event.is_set)
                if needs_translated_description(novel):
                    raise AppError("Translation backend did not return a translated synopsis.")
                return
            full = item["mode"] == "full"
            prompt_kwargs = (
                {"glossary_prompt_entries": rolling_prompt}
                if rolling_prompt is not None
                else {}
            )
            translate_chapter(
                novel,
                item["filename"],
                populate_glossary=full,
                should_abort=abort_event.is_set,
                defer_existing_glossary_updates=full,
                deferred_existing_glossary_updates=(
                    pending_existing_glossary_updates if full else None
                ),
                on_glossary_ready=glossary_ready_then_wait_for_slot,
                **prompt_kwargs,
            )

        phase_before_limit: tuple[str, str] | None = None
        try:
            if load_config().get("codex_wait_for_limit_reset", True):
                # A used-up Codex window holds this chapter's request and
                # retries it unchanged once the window resets.
                with wait_out_codex_usage_limit(
                    abort_event.is_set, wait_for_limit, resume_after_limit
                ):
                    translate_item()
            else:
                translate_item()
        finally:
            if holds_slot:
                release_translation_slot()

    started = time.monotonic()
    with _bulk_lock:
        queued = sum(1 for item in load_bulk_state(novel)["items"] if item["status"] == "pending")
    log_activity(
        "bulk_started",
        novel=novel,
        chapters=queued,
        concurrency=translation_concurrency_for_config(load_config()) or "unlimited",
    )

    try:
        while True:
            reap_finished()
            if stop_dispatch or abort_event.is_set():
                break
            limit = translation_concurrency_limit(load_config())
            window_full = False
            with _bulk_lock:
                state = load_bulk_state(novel)
                if abort_event.is_set() or state.get("aborted", False):
                    break
                position, current = next(
                    (
                        (index, item)
                        for index, item in enumerate(state["items"])
                        if item["status"] == "pending"
                    ),
                    (-1, None),
                )
                if current is None and not _bulk_feeds.get(novel):
                    break
                if current is not None:
                    window_full = claim_next_chapter(state, position, current, limit)
            if current is None:
                # A download is still saving chapters: wait for the next one,
                # marking chapters done as their translations finish.
                if in_flight:
                    done, _ = wait(set(in_flight), timeout=0.5, return_when=FIRST_COMPLETED)
                    reap(done)
                else:
                    abort_event.wait(0.5)
                continue
            if window_full:
                done, _ = wait(set(in_flight), return_when=FIRST_COMPLETED)
                reap(done)
                continue

            rolling_state = None
            rolling_prompt = None
            glossary_before: list[dict[str, Any]] = []
            chapter_text = ""
            uses_rolling = (
                current["mode"] == "full"
                and load_config().get("glossary_strategy", "full") == "rolling"
            )
            ready, ready_glossary, on_glossary_ready = _glossary_ready_signal()

            try:
                if uses_rolling:
                    saved_rolling_state = normalize_rolling_glossary_state(
                        state.get("rolling_glossary")
                    )
                    if (
                        saved_rolling_state is not None
                        and saved_rolling_state["processed"]
                        >= ROLLING_GLOSSARY_REFRESH_INTERVAL
                    ):
                        flush_pending_glossary_updates(
                            novel, pending_existing_glossary_updates
                        )
                    glossary_before = load_glossary(novel)
                    chapter_text = source_path(novel, current["filename"]).read_text(
                        encoding="utf-8"
                    )
                    rolling_state, rolling_prompt = prepare_rolling_glossary_prompt(
                        novel,
                        current["filename"],
                        chapter_text,
                        glossary_before,
                        state.get("rolling_glossary"),
                    )
                    with _bulk_lock:
                        prepared_state = load_bulk_state(novel)
                        prepared_state["rolling_glossary"] = rolling_state
                        save_bulk_state(novel, prepared_state)
                future = executor.submit(run_item, current, rolling_prompt, on_glossary_ready)
            except Exception as exc:
                future = Future()
                future.set_exception(exc)
            future.add_done_callback(lambda _future, ready=ready: ready.set())
            in_flight[future] = current

            # Hold the next glossary step until this chapter's glossary is
            # settled. That can take hours while a usage limit holds it, so
            # chapters finishing meanwhile are still marked done.
            while not ready.wait(0.5):
                reap_finished()
            if future.done() and future.exception() is not None:
                continue
            with _bulk_lock:
                if not still_owner():
                    break
                state = load_bulk_state(novel)
                if rolling_state is not None:
                    glossary_after = (
                        ready_glossary[0] if ready_glossary else load_glossary(novel)
                    )
                    state["rolling_glossary"] = finish_rolling_glossary_chapter(
                        rolling_state, chapter_text, glossary_before, glossary_after
                    )
                elif current["mode"] == "full":
                    state.pop("rolling_glossary", None)
                save_bulk_state(novel, state)

        while in_flight:
            done, _ = wait(set(in_flight), return_when=FIRST_COMPLETED)
            reap(done)
    finally:
        if in_flight:
            wait(set(in_flight))
        executor.shutdown(wait=True)
        with _bulk_lock:
            flush_pending_glossary_updates(novel, pending_existing_glossary_updates)
            final_state = load_bulk_state(novel)
            if _bulk_workers.get(novel) is current_thread():
                _bulk_workers.pop(novel, None)
                _bulk_abort_events.pop(novel, None)
                # A chapter a download queued while this worker was stopping
                # still needs a worker.
                restart = not abort_event.is_set() and not final_state.get(
                    "aborted", False
                ) and any(item["status"] == "pending" for item in final_state["items"])
                final_state["running"] = restart
                save_bulk_state(novel, final_state)
                if restart:
                    _start_worker(novel)
        counts: dict[str, int] = {}
        for item in final_state["items"]:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        log_activity(
            "bulk_aborted" if abort_event.is_set() else "bulk_finished",
            novel=novel,
            seconds=round(time.monotonic() - started, 1),
            **counts,
        )
