from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from scraper.download_69shuba import parse_chapter_number
from scraper.download_twkan import (
    OUTPUT_ROOT, ProgressCallback, download_cover, fetch_text, remove_existing_chapter_files, safe_name,
)
from scraper.library import ChapterLink, has_cover, renumber_title, save_source_url, validate_chapter_range

HOSTS = {"novel543.com", "www.novel543.com"}
REQUEST_DELAY = 1.0
PAGE_MARKER = re.compile(r"\s*\((\d+)/(\d+)\)$")


def book_page_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc.lower() not in HOSTS:
        raise ValueError("This scraper only supports novel543.com URLs.")
    match = re.match(r"/(\d+)(?:/|$)", parsed.path)
    if not match:
        raise ValueError(f"Could not infer book id from URL: {url}")
    return f"https://www.novel543.com/{match[1]}/"


def extract_book(html: str) -> tuple[str, str | None]:
    """Read the book name and cover URL from the book page."""
    soup = BeautifulSoup(html, "html.parser")
    name = soup.select_one('meta[name="og:novel:book_name"]')
    if not name or not safe_name(name.get("content", "")):
        raise RuntimeError("Could not determine book name from novel543 page.")
    cover = soup.select_one('meta[name="og:image"]')
    return name["content"].strip(), cover.get("content") if cover else None


def extract_chapter_links(html: str, book_url: str) -> list[ChapterLink]:
    """Number chapters by their URL; numbers in the titles can repeat or skip."""
    links: dict[int, ChapterLink] = {}
    for anchor in BeautifulSoup(html, "html.parser").select("ul.all a[href]"):
        url = urljoin(book_url, anchor["href"])
        match = re.fullmatch(re.escape(book_url) + r"\d+_(\d+)\.html", url)
        if match:
            number = int(match[1])
            links.setdefault(number, (number, anchor.get_text(" ", strip=True), url))
    if not links:
        raise RuntimeError("No chapter links were found on the novel543 chapter list.")
    return [links[number] for number in sorted(links)]


def extract_page(html: str, page: int) -> tuple[str, list[str], int]:
    """Return the title, lines and page count from one page of a chapter."""
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one(".chapter-content h1")
    content = soup.select_one(".chapter-content .content")
    if not heading or not content:
        raise RuntimeError("Could not find chapter content on novel543 page.")
    title = heading.get_text(" ", strip=True)
    if title.startswith("章節錯誤"):
        raise RuntimeError("novel543 lists this chapter but says its text is currently unavailable.")
    marker = PAGE_MARKER.search(title)
    current, total = (int(marker[1]), int(marker[2])) if marker else (1, 1)
    if current != page:
        raise RuntimeError(f"Expected page {page} of a novel543 chapter but got: {title}")
    title = PAGE_MARKER.sub("", title)

    # Story paragraphs are direct children; ads and site notices sit in nested divs.
    lines = [p.get_text().strip() for p in content.find_all("p", recursive=False)]
    lines = [line for line in lines if line]
    if page == 1 and lines and title.startswith("第"):
        # Some chapters repeat the title, even joined to the first sentence.
        lines[0] = lines[0].removeprefix(title).strip()
        lines = [line for line in lines if line]
    if not lines:
        raise RuntimeError(f"Empty novel543 chapter page: {title}")
    return title, lines, total


def fetch_chapter(url: str) -> tuple[str, str]:
    title, lines, total = extract_page(fetch_text(url), 1)
    for page in range(2, total + 1):
        time.sleep(REQUEST_DELAY)
        lines += extract_page(fetch_text(url.removesuffix(".html") + f"_{page}.html"), page)[1]
    return title, "\n".join(lines)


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
    book_url = book_page_url(url)
    if progress:
        progress({"stage": "fetching", "current": 0, "total": 0, "message": "Fetching book pages..."})
    title, cover_url = extract_book(fetch_text(book_url))
    book_name = novel or safe_name(title)
    chapters = extract_chapter_links(fetch_text(book_url + "dir"), book_url)
    selected = [chapter for chapter in chapters if start <= chapter[0] <= end]
    if not selected:
        raise RuntimeError("No chapters matched the requested range.")

    output_dir = output_root / book_name / "source"
    output_dir.mkdir(parents=True, exist_ok=True)
    save_source_url(output_dir, book_name, url, chapter_offset, since_chapter=start + chapter_offset)
    files: list[str] = []

    def report(message: str, **extra) -> None:
        if progress:
            progress({"stage": "downloading", "current": len(files), "total": len(selected),
                      "message": message, "novel": book_name, **extra})

    report(f"Downloading {len(selected)} chapters...")
    if not (novel and has_cover(output_dir)):
        download_cover(cover_url, output_dir, book_url)

    for source_number, listed_title, chapter_url in selected:
        chapter_number = source_number + chapter_offset
        report(f"Downloading chapter {chapter_number}: {listed_title}")
        time.sleep(REQUEST_DELAY)
        try:
            title, content = fetch_chapter(chapter_url)
        except RuntimeError as exc:
            raise RuntimeError(f"Chapter {chapter_number} ({listed_title}): {exc}") from exc
        title = re.sub(r"第\s*(\d+)\s*章", r"第\1章", title, count=1)
        title = renumber_title(title, source_number, parse_chapter_number)
        filename = f"{chapter_number:03d}_{safe_name(title)}.txt"
        remove_existing_chapter_files(output_dir, chapter_number)
        (output_dir / filename).write_text(f"{title}\n\n{content}\n", encoding="utf-8")
        files.append(filename)
        report(f"Saved chapter {chapter_number}: {title}", saved_file=filename)

    return {"novel": book_name, "source_url": url, "output_dir": str(output_dir),
            "chapter_count": len(files), "files": files}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Download a chapter range from a novel543.com book.")
    parser.add_argument("url", help="Book URL, for example https://www.novel543.com/0517654496/")
    parser.add_argument("start", type=int)
    parser.add_argument("end", type=int)
    args = parser.parse_args()
    download_range(args.url, args.start, args.end, progress=lambda event: print(event["message"]))
