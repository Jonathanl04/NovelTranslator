"""Fetch the synopsis of every library book that does not have one yet.

Books downloaded before descriptions were saved only gain one on their next
download. Run this once to fill them in from each book's source page:

    python -m scraper.backfill_descriptions [--dry-run]
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from scraper import download_69shuba, download_qidian, download_twkan, download_uukanshu
from scraper.library import read_metadata, save_description, source_history

FETCHERS: dict[str, Callable[[str], str]] = {
    "69shuba.com": download_69shuba.fetch_description,
    "www.69shuba.com": download_69shuba.fetch_description,
    "uukanshu.cc": download_uukanshu.fetch_description,
    "www.uukanshu.cc": download_uukanshu.fetch_description,
    "twkan.com": download_twkan.fetch_description,
    "www.twkan.com": download_twkan.fetch_description,
    "qidian.com": download_qidian.fetch_description,
    "www.qidian.com": download_qidian.fetch_description,
}


def source_urls(metadata: dict[str, object]) -> list[str]:
    """Return the book's source URLs, the one it was first downloaded from first."""
    urls: list[str] = []
    for source in source_history(metadata):
        url = source.get("url")
        if isinstance(url, str) and url and url not in urls:
            urls.append(url)
    return urls


def backfill(output_root: Path, dry_run: bool = False, delay: float = 1.0) -> dict[str, int]:
    counts = {"saved": 0, "failed": 0, "skipped": 0}
    books = sorted(path for path in output_root.iterdir() if (path / "source").is_dir())
    for book_dir in books:
        metadata = read_metadata(book_dir)
        if str(metadata.get("description", "")).strip():
            continue
        urls = [url for url in source_urls(metadata) if urlparse(url).hostname in FETCHERS]
        if not urls:
            counts["skipped"] += 1
            print(f"skip    {book_dir.name}: no supported source URL")
            continue
        description = ""
        for url in urls:
            try:
                description = FETCHERS[urlparse(url).hostname](url)
            except Exception as exc:  # noqa: BLE001 - report and try the next source
                print(f"error   {book_dir.name}: {url}: {exc}")
            time.sleep(delay)
            if description:
                break
        if not description:
            counts["failed"] += 1
            print(f"none    {book_dir.name}")
            continue
        counts["saved"] += 1
        print(f"saved   {book_dir.name}: {description[:60]!r}")
        if not dry_run:
            save_description(book_dir / "source", description)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch missing book descriptions from their source pages.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and print descriptions without saving them.")
    parser.add_argument("--output-root", type=Path, default=download_twkan.OUTPUT_ROOT, help="Library folder to fill in.")
    args = parser.parse_args()
    counts = backfill(args.output_root, dry_run=args.dry_run)
    print(", ".join(f"{count} {name}" for name, count in counts.items()))


if __name__ == "__main__":
    main()
