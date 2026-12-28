"""Library bookkeeping shared by the site downloaders."""

from __future__ import annotations

import json
import time
from bisect import bisect_left
from collections import Counter
from pathlib import Path

MAX_SOURCE_HISTORY = 20
# More chapters than this under one number means the site restarts its numbering
# (say, for each volume), which title numbers cannot tell apart.
MAX_PARTS_PER_CHAPTER = 10

ChapterLink = tuple[int, str, str]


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


def order_chapter_links(links: list[ChapterLink]) -> list[ChapterLink]:
    """Sort (number, title, url) links, given in page order, by chapter number.

    Authors sometimes misnumber a chapter, so a number read from the title can
    belong to two chapters. The one that fits the page's running order keeps
    the number; the other takes the number of the chapter it follows on the
    page, so it stays in story order and neither replaces the other.
    """
    counts = Counter(number for number, _, _ in links)
    if len(counts) == len(links):
        return sorted(links, key=lambda item: item[0])

    pairs = list(zip(links, links[1:]))
    descending = sum(a[0] > b[0] for a, b in pairs) > sum(a[0] < b[0] for a, b in pairs)
    ordered = list(reversed(links)) if descending else list(links)
    in_sequence = _longest_increasing_run([number for number, _, _ in ordered])

    # A number whose chapters are all out of sequence still belongs to one of them.
    owners = {ordered[index][0]: index for index in in_sequence}
    for index, (number, _, _) in enumerate(ordered):
        owners.setdefault(number, index)

    result: list[ChapterLink] = []
    previous = ordered[min(in_sequence)][0]
    for index, (number, title, url) in enumerate(ordered):
        if owners[number] == index:
            result.append((number, title, url))
            if index in in_sequence:
                previous = number
        elif title != ordered[owners[number]][1]:  # Not just the same chapter listed twice.
            result.append((previous, title, url))
    owner_urls = {ordered[index][2] for index in owners.values()}
    # Within a number, its own chapter comes first; the sort keeps page order for the rest.
    return sorted(result, key=lambda item: (item[0], item[2] not in owner_urls))


def _longest_increasing_run(numbers: list[int]) -> set[int]:
    """Indexes of a longest strictly increasing subsequence."""
    tails: list[int] = []
    tail_indexes: list[int] = []
    before: list[int | None] = []
    for index, number in enumerate(numbers):
        length = bisect_left(tails, number)
        before.append(tail_indexes[length - 1] if length else None)
        if length == len(tails):
            tails.append(number)
            tail_indexes.append(index)
        elif number < tails[length]:  # On a tie, the earlier chapter keeps its place.
            tails[length] = number
            tail_indexes[length] = index
    chosen: set[int] = set()
    current = tail_indexes[-1] if tail_indexes else None
    while current is not None:
        chosen.add(current)
        current = before[current]
    return chosen


def select_chapters(
    links: list[ChapterLink], start: int, end: int
) -> list[tuple[int, list[tuple[str, str]]]]:
    """Group the links in a range as (number, [(title, url), ...])."""
    groups: dict[int, list[tuple[str, str]]] = {}
    for number, title, url in links:
        if start <= number <= end:
            groups.setdefault(number, []).append((title, url))
    if not groups:
        raise RuntimeError("No chapters matched the requested range.")
    for number, parts in groups.items():
        if len(parts) > MAX_PARTS_PER_CHAPTER:
            raise RuntimeError(
                f"The site lists {len(parts)} chapters that would all be saved as chapter {number}. "
                "Its chapter numbers seem to restart, so they cannot be downloaded by number."
            )
    return sorted(groups.items())


def join_chapter_parts(parts: list[tuple[str, str]]) -> tuple[str, str]:
    """Merge (title, content) parts; later parts keep their title as a heading."""
    title, content = parts[0]
    return title, "\n\n".join([content, *(f"{name}\n\n{text}" for name, text in parts[1:])])
