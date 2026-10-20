"""Library bookkeeping shared by the site downloaders."""

from __future__ import annotations

import json
import time
from pathlib import Path

MAX_SOURCE_HISTORY = 20


def read_metadata(book_dir: Path) -> dict[str, object]:
    path = book_dir / "metadata.json"
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_metadata(book_dir: Path, metadata: dict[str, object]) -> None:
    path = book_dir / "metadata.json"
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary_path.replace(path)


def source_history(metadata: dict[str, object]) -> list[dict[str, object]]:
    sources = metadata.get("sources")
    history = [item for item in sources if isinstance(item, dict)] if isinstance(sources, list) else []
    legacy_url = metadata.get("source_url")
    if not history and isinstance(legacy_url, str) and legacy_url:
        # Books downloaded before history was tracked only know their latest source.
        history.append(
            {
                "url": legacy_url,
                "chapter_offset": chapter_offset_of(metadata),
                "since_chapter": None,
                "added_at": None,
            }
        )
    return history


def chapter_offset_of(metadata: dict[str, object]) -> int:
    value = metadata.get("chapter_offset", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def save_source_url(
    output_dir: Path,
    novel: str,
    source_url: str,
    chapter_offset: int = 0,
    since_chapter: int | None = None,
) -> None:
    """Make source_url the book's current source.

    Book chapter numbers are source chapter numbers plus chapter_offset, which
    lets a book continue from another site whose numbering differs.
    """
    book_dir = output_dir.parent
    metadata = read_metadata(book_dir)
    history = source_history(metadata)
    latest = history[-1] if history else None
    if not latest or latest.get("url") != source_url or latest.get("chapter_offset") != chapter_offset:
        history.append(
            {
                "url": source_url,
                "chapter_offset": chapter_offset,
                "since_chapter": since_chapter,
                "added_at": time.time(),
            }
        )
    metadata["name"] = novel
    metadata["source_url"] = source_url
    metadata["chapter_offset"] = chapter_offset
    metadata["sources"] = history[-MAX_SOURCE_HISTORY:]
    write_metadata(book_dir, metadata)


def validate_chapter_range(start: int, end: int, chapter_offset: int) -> None:
    if start < 1 or end < start:
        raise ValueError("Invalid chapter range: start must be >= 1 and end must be >= start.")
    if start + chapter_offset < 1:
        raise ValueError("Chapter offset would number chapters below 1.")


def has_cover(output_dir: Path) -> bool:
    return any(output_dir.glob("cover.*"))
