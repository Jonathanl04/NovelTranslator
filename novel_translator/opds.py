"""OPDS 1.2 acquisition feed so e-readers (KOReader) can pull EPUB exports.

Every URL the reader needs lives under ``/opds`` so a reverse proxy (for
example a Cloudflare Access bypass rule) can expose just this path.  Download
links carry a ``v`` query value that changes whenever the exported EPUB would
change; KOReader's catalog sync only notices new links, so this is what lets
it pick up new chapters.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import settings
from .chapters import cover_path, list_chapters, list_novels, safe_segment
from .novel_names import load_novel_display_name

FEED_PATH = "/opds"
BOOK_PREFIX = "/opds/books/"
COVER_PREFIX = "/opds/covers/"
FEED_CONTENT_TYPE = "application/atom+xml;profile=opds-catalog;kind=acquisition;charset=utf-8"
AUTH_REALM = "Novel Translator OPDS"


def opds_credentials() -> tuple[str, str] | None:
    """Return (username, password) when OPDS auth is enabled, else None."""
    password = os.environ.get("NOVEL_TRANSLATOR_OPDS_PASSWORD", "")
    if not password:
        return None
    return os.environ.get("NOVEL_TRANSLATOR_OPDS_USERNAME", "kindle"), password


def opds_authorized(authorization: str | None) -> bool:
    credentials = opds_credentials()
    if credentials is None:
        return True
    scheme, _, encoded = (authorization or "").partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    # Compare both fields without short-circuiting to avoid a timing hint.
    user_ok = hmac.compare_digest(username.encode(), credentials[0].encode())
    pass_ok = hmac.compare_digest(password.encode(), credentials[1].encode())
    return user_ok and pass_ok


def book_version(
    novel: str,
    output_root: Path | None = None,
    translated_root: Path | None = None,
) -> tuple[str, int, int]:
    """Return (version, translated chapter count, newest chapter mtime_ns).

    The version starts with the chapter count so it is readable in logs, and
    ends with a short hash over everything the EPUB is built from, so a
    re-translated chapter, a new cover, or a renamed title also bumps it.
    """
    output_root = output_root or settings.OUTPUT_ROOT
    translated_root = translated_root or settings.TRANSLATED_ROOT
    chapters = [
        chapter
        for chapter in list_chapters(novel, output_root, translated_root)
        if chapter["translated"]
    ]
    digest = hashlib.sha256()
    digest.update(load_novel_display_name(novel, output_root).encode("utf-8"))
    newest = 0
    for chapter in chapters:
        # Stat the file itself: the chapter index only refreshes when files are
        # added or removed, so its cached size misses in-place re-translations.
        translated_file = translated_root / novel / "translated" / chapter["filename"]
        try:
            stat = translated_file.stat()
            size, mtime = stat.st_size, stat.st_mtime_ns
        except OSError:
            size, mtime = 0, 0
        newest = max(newest, mtime)
        digest.update(f"\0{chapter['filename']}\0{size}\0{mtime}".encode("utf-8"))
    cover = cover_path(novel, output_root)
    if cover:
        digest.update(f"\0{cover.name}\0{_mtime_ns(cover)}".encode("utf-8"))
    return f"{len(chapters)}-{digest.hexdigest()[:10]}", len(chapters), newest


def build_opds_feed(
    output_root: Path | None = None,
    translated_root: Path | None = None,
) -> bytes:
    output_root = output_root or settings.OUTPUT_ROOT
    translated_root = translated_root or settings.TRANSLATED_ROOT
    entries: list[dict[str, Any]] = []
    for novel in list_novels(output_root):
        version, count, updated = book_version(novel, output_root, translated_root)
        if count == 0:
            continue
        entries.append(
            {
                "novel": novel,
                "title": load_novel_display_name(novel, output_root),
                "version": version,
                "count": count,
                "updated": updated,
                "cover": cover_path(novel, output_root),
            }
        )
    # KOReader's sync treats the first entry as the newest, so most recently
    # updated books must come first.
    entries.sort(key=lambda entry: entry["updated"], reverse=True)

    feed_updated = _iso(max((entry["updated"] for entry in entries), default=0))
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/"'
        ' xmlns:opds="http://opds-spec.org/2010/catalog">\n'
        f"  <id>urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'novel-translator-opds')}</id>\n"
        "  <title>Novel Translator</title>\n"
        f"  <updated>{feed_updated}</updated>\n"
        f'  <link rel="self" href="{FEED_PATH}" type="{_attr(FEED_CONTENT_TYPE)}"/>\n'
        f'  <link rel="start" href="{FEED_PATH}" type="{_attr(FEED_CONTENT_TYPE)}"/>\n'
    ]
    for entry in entries:
        parts.append(_entry_xml(entry))
    parts.append("</feed>\n")
    return "".join(parts).encode("utf-8")


def novel_from_book_path(path: str) -> str:
    """Map ``/opds/books/<novel>.epub`` back to a safe novel directory name."""
    name = urllib.parse.unquote(path[len(BOOK_PREFIX):])
    if name.lower().endswith(".epub"):
        name = name[: -len(".epub")]
    return safe_segment(name, "novel")


def novel_from_cover_path(path: str) -> str:
    return safe_segment(urllib.parse.unquote(path[len(COVER_PREFIX):]), "novel")


def _entry_xml(entry: dict[str, Any]) -> str:
    novel = entry["novel"]
    quoted = urllib.parse.quote(novel, safe="")
    version = urllib.parse.quote(entry["version"], safe="")
    # Same identifier as the EPUB itself (see epub.build_translated_epub).
    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, novel)}"
    lines = [
        "  <entry>\n",
        f"    <id>{book_id}</id>\n",
        # KOReader names the downloaded file after the title, so it must stay
        # stable for the reading position to survive an overwrite.  No author
        # is emitted for the same reason (it would be prefixed to the name).
        f"    <title>{html.escape(entry['title'])}</title>\n",
        f"    <updated>{_iso(entry['updated'])}</updated>\n",
        "    <dc:language>en</dc:language>\n",
        f"    <content type=\"text\">{entry['count']} translated chapters</content>\n",
        f'    <link rel="http://opds-spec.org/acquisition" type="application/epub+zip"'
        f' href="{BOOK_PREFIX}{quoted}.epub?v={version}"/>\n',
    ]
    cover = entry["cover"]
    if cover:
        cover_type = "image/png" if cover.suffix.lower() == ".png" else "image/jpeg"
        if cover.suffix.lower() in {".webp", ".gif"}:
            cover_type = f"image/{cover.suffix.lower()[1:]}"
        href = f"{COVER_PREFIX}{quoted}?v={version}"
        lines.append(f'    <link rel="http://opds-spec.org/image" type="{cover_type}" href="{href}"/>\n')
        lines.append(
            f'    <link rel="http://opds-spec.org/image/thumbnail" type="{cover_type}" href="{href}"/>\n'
        )
    lines.append("  </entry>\n")
    return "".join(lines)


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _iso(mtime_ns: int) -> str:
    moment = datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _attr(value: str) -> str:
    return html.escape(value, quote=True)
