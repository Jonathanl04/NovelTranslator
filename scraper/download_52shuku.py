from __future__ import annotations

import argparse
import re
import sys
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from scraper.download_twkan import (
    OUTPUT_ROOT, ProgressCallback, fetch_text, remove_existing_chapter_files, safe_name,
)
from scraper.library import save_source_url, validate_chapter_range

HOSTS = {"52shuku.net", "www.52shuku.net"}
HEADING = re.compile(r"^第(\d+)章(?:\s|$)")


def extract_page(html: str) -> list[tuple[int | None, str]]:
    soup = BeautifulSoup(html, "html.parser")
    # The final story paragraph can be unclosed, nesting the footer inside it.
    lines = []
    for paragraph in soup.select("article.article-content p"):
        for nested in paragraph.find_all("p", recursive=False):
            nested.extract()
        line = paragraph.get_text().strip()
        if line.startswith("传送门：") or ("52书库" in line and line.startswith(("哦豁，", "小贴士:"))):
            break
        if line and line != "↑":
            match = HEADING.match(line)
            lines.append((int(match[1]) if match else None, line))
    if not lines:
        raise RuntimeError("No reading text found on 52shuku page.")
    return lines


def download_range(
    url: str,
    start: int,
    end: int,
    output_root: Path = OUTPUT_ROOT,
    progress: ProgressCallback | None = None,
    novel: str | None = None,
    chapter_offset: int = 0,
) -> dict[str, object]:
    validate_chapter_range(start, end, chapter_offset)
    if urlparse(url).netloc.lower() not in HOSTS:
        raise ValueError("This scraper only supports 52shuku.net URLs.")
    if progress:
        progress({"stage": "fetching", "current": 0, "total": 0, "message": "Fetching book page..."})
    index = BeautifulSoup(fetch_text(url), "html.parser")
    title = index.select_one("h1.article-title")
    pages = [urljoin(url, a["href"]) for a in index.select("li.mulu a[href]")]
    if not title or not pages or any(urlparse(page).netloc.lower() not in HOSTS for page in pages):
        raise RuntimeError("Expected a 52shuku book index with reading pages.")
    book_name = novel or safe_name(title.get_text(strip=True).split("_", 1)[0])
    if not book_name:
        raise RuntimeError("Missing 52shuku book name.")
    output_dir = output_root / book_name / "source"
    files: list[str] = []

    def report(message: str, **extra) -> None:
        if progress:
            progress({"stage": "downloading", "current": len(files), "total": end - start + 1,
                      "message": message, "novel": book_name, **extra})

    @lru_cache(maxsize=32)
    def read_page(i: int):
        report(f"Reading page {i + 1} of {len(pages)}...")
        time.sleep(1)
        return extract_page(fetch_text(pages[i]))

    # Search by the first heading at or after the midpoint. Some pages
    # contain only the continuation of a chapter from an earlier page.
    low, high = 0, len(pages)
    while start > 1 and high - low > 8:
        mid = (low + high) // 2
        heading = next(((i, n) for i in range(mid, high) for n, _ in read_page(i) if n), None)
        if not heading or heading[1] > start:
            high = mid
        elif heading[1] == start:
            low = heading[0]
            break
        else:
            low = heading[0]

    def save_chapter(number: int, heading: str, body: list[str]) -> None:
        if not body:
            raise RuntimeError(f"Empty chapter: {heading}")
        if not files:
            output_dir.mkdir(parents=True, exist_ok=True)
            save_source_url(output_dir, book_name, url, chapter_offset, since_chapter=start + chapter_offset)
        local_number = number + chapter_offset
        filename = f"{local_number:03d}_{safe_name(heading)}.txt"
        remove_existing_chapter_files(output_dir, local_number)
        (output_dir / filename).write_text(heading + "\n\n" + "\n".join(body) + "\n", encoding="utf-8")
        files.append(filename)
        report(f"Saved chapter {local_number}: {heading}", saved_file=filename)

    current = None
    body = []
    for number, line in (item for i in range(low, len(pages)) for item in read_page(i)):
        if number is None:
            if current is not None:
                body.append(line)
            continue
        if current is not None:
            save_chapter(current, chapter_title, body)
        if number > end:
            break
        if number >= start:
            current, chapter_title, body = number, line, []
    else:
        if current is not None:
            save_chapter(current, chapter_title, body)
    if not files:
        raise RuntimeError("No chapters matched the requested range.")
    return {"novel": book_name, "source_url": url, "output_dir": str(output_dir),
            "chapter_count": len(files), "files": files}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Download a chapter range from a 52shuku.net book index.")
    parser.add_argument("url")
    parser.add_argument("start", type=int)
    parser.add_argument("end", type=int)
    args = parser.parse_args()
    download_range(args.url, args.start, args.end, progress=lambda event: print(event["message"]))
