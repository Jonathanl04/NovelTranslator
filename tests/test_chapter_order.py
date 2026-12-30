from __future__ import annotations

import tests  # noqa: F401  (first: points data paths at a temp folder)
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scraper.download_69shuba import download_range
from scraper.download_uukanshu import parse_chapter_number
from scraper.library import (
    MAX_PARTS_PER_CHAPTER,
    chinese_numeral,
    order_chapter_links,
    renumber_title,
    select_chapters,
)


def links(*numbers: int) -> list[tuple[int, str, str]]:
    return [(number, f"title {position}", f"url {position}") for position, number in enumerate(numbers)]


def placed(items: list[tuple[int, str, str]]) -> list[tuple[int, int]]:
    """(assigned number, page position) pairs."""
    return [(number, int(url.split()[1])) for number, _, url in items]


class ChapterOrderTests(unittest.TestCase):
    def test_unique_numbers_are_only_sorted(self) -> None:
        self.assertEqual(placed(order_chapter_links(links(3, 1, 2))), [(1, 1), (2, 2), (3, 0)])

    def test_misnumbered_later_chapters_follow_the_chapter_before_them(self) -> None:
        self.assertEqual(
            placed(order_chapter_links(links(1, 2, 3, 4, 5, 2, 3, 6))),
            [(1, 0), (2, 1), (3, 2), (4, 3), (5, 4), (5, 5), (5, 6), (6, 7)],
        )

    def test_newest_first_list_gives_the_same_order(self) -> None:
        self.assertEqual(
            placed(order_chapter_links(links(6, 3, 2, 5, 4, 3, 2, 1))),
            [(1, 7), (2, 6), (3, 5), (4, 4), (5, 3), (5, 2), (5, 1), (6, 0)],
        )

    def test_two_part_chapter_keeps_both_parts_in_order(self) -> None:
        self.assertEqual(placed(order_chapter_links(links(1, 2, 2, 3))), [(1, 0), (2, 1), (2, 2), (3, 3)])

    def test_latest_chapter_block_above_the_list_does_not_disturb_it(self) -> None:
        self.assertEqual(
            placed(order_chapter_links(links(6, 1, 2, 3, 4, 2, 5))),
            [(1, 1), (2, 2), (3, 3), (4, 4), (4, 5), (5, 6), (6, 0)],
        )

    def test_same_chapter_listed_twice_is_kept_once(self) -> None:
        items = [(1, "a", "url 0"), (2, "b", "url 1"), (2, "b", "url 2"), (3, "c", "url 3")]
        self.assertEqual(placed(order_chapter_links(items)), [(1, 0), (2, 1), (3, 3)])

    def test_restarted_numbering_is_refused_only_where_it_collides(self) -> None:
        count = MAX_PARTS_PER_CHAPTER + 5
        ordered = order_chapter_links(links(*range(1, 31), *range(1, count + 1)))
        self.assertEqual(len(select_chapters(ordered, 1, 29)), 29)
        with self.assertRaisesRegex(RuntimeError, "seem to restart"):
            select_chapters(ordered, 1, 30)

    def test_misnumbered_chapters_fill_the_gap_they_leave(self) -> None:
        # 3 and 4 are missing, and two later numbers appear in their place.
        expected = [(1, 0), (2, 1), (3, 2), (4, 3), (5, 4), (6, 5), (7, 6), (8, 7)]
        self.assertEqual(placed(order_chapter_links(links(1, 2, 7, 8, 5, 6, 7, 8))), expected)
        self.assertEqual(
            placed(order_chapter_links(links(8, 7, 6, 5, 8, 7, 2, 1))),
            [(number, 8 - number) for number in range(1, 9)],
        )
        # An earlier number in the gap.
        self.assertEqual(placed(order_chapter_links(links(1, 2, 3, 2, 5))), [(1, 0), (2, 1), (3, 2), (4, 3), (5, 4)])

    def test_first_of_two_equal_numbers_takes_the_missing_one_before(self) -> None:
        self.assertEqual(placed(order_chapter_links(links(1, 3, 3, 4))), [(1, 0), (2, 1), (3, 2), (4, 3)])

    def test_gap_of_another_size_is_not_guessed_at(self) -> None:
        self.assertEqual(placed(order_chapter_links(links(1, 2, 3, 2, 6))), [(1, 0), (2, 1), (3, 2), (3, 3), (6, 4)])

    def test_renumbered_title_keeps_its_numeral_style(self) -> None:
        self.assertEqual(renumber_title("第三百八十九章 甲", 369, parse_chapter_number), "第三百六十九章 甲")
        self.assertEqual(renumber_title("第389章 甲", 369, parse_chapter_number), "第369章 甲")
        for title in ("第三百六十九章 甲", "番外 甲"):
            self.assertEqual(renumber_title(title, 369, parse_chapter_number), title)

    def test_chinese_numerals_read_back_as_the_same_number(self) -> None:
        for number in range(1, 10000):
            self.assertEqual(parse_chapter_number(f"第{chinese_numeral(number)}章"), number)
        self.assertEqual([chinese_numeral(n) for n in (10, 12, 110, 305, 1005)], ["十", "十二", "一百一十", "三百零五", "一千零五"])

    def test_download_gives_a_misnumbered_chapter_its_own_file(self) -> None:
        titles = ["第一章 甲", "第九章 乙", "第三章 丙", "第九章 丁"]
        base = "https://www.69shuba.com"
        pages = {f"{base}/book/9.htm": "<h1>书</h1>"}
        pages[f"{base}/book/9/"] = "".join(
            f'<a href="/txt/9/{index}">{title}</a>' for index, title in enumerate(titles)
        )
        for index, title in enumerate(titles):
            pages[f"{base}/txt/9/{index}"] = f'<h1>{title}</h1><div class="txtnav">正文{index}</div>'
        with TemporaryDirectory() as directory:
            with patch("scraper.download_69shuba.fetch_text", side_effect=lambda url: pages[url]):
                download_range(f"{base}/book/9.htm", 1, 3, output_root=Path(directory))
            source = Path(directory) / "书" / "source"
            self.assertEqual(
                (source / "002_第二章 乙.txt").read_text(encoding="utf-8"), "第二章 乙\n\n正文1\n"
            )

    def test_download_saves_misnumbered_chapter_after_the_one_it_follows(self) -> None:
        titles = ["第1章 甲", "第2章 乙", "第3章 丙", "第二章 丁", "第4章 戊"]
        base = "https://www.69shuba.com"
        pages = {f"{base}/book/9.htm": "<h1>书</h1>"}
        pages[f"{base}/book/9/"] = "".join(
            f'<a href="/txt/9/{index}">{title}</a>' for index, title in enumerate(titles)
        )
        for index, title in enumerate(titles):
            pages[f"{base}/txt/9/{index}"] = f'<h1>{title}</h1><div class="txtnav">正文{index}</div>'
        saved: list[str] = []

        def progress(state: dict[str, object]) -> None:
            if state.get("saved_file"):
                saved.append(str(state["saved_file"]))

        with TemporaryDirectory() as directory:
            with patch("scraper.download_69shuba.fetch_text", side_effect=lambda url: pages[url]):
                download_range(f"{base}/book/9.htm", 1, 4, output_root=Path(directory), progress=progress)
            source = Path(directory) / "书" / "source"
            self.assertEqual(
                sorted(path.name for path in source.glob("*.txt")),
                ["001_第1章 甲.txt", "002_第2章 乙.txt", "003_第3章 丙.txt", "004_第4章 戊.txt"],
            )
            self.assertIn("正文1", (source / "002_第2章 乙.txt").read_text(encoding="utf-8"))
            self.assertEqual(
                (source / "003_第3章 丙.txt").read_text(encoding="utf-8"),
                "第3章 丙\n\n正文2\n\n第二章 丁\n\n正文3\n",
            )
        self.assertEqual(len(saved), 4)


if __name__ == "__main__":
    unittest.main()
