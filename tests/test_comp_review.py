from __future__ import annotations

import argparse
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from plexadm import cli
from plexadm.comp_review import (
    ALL_CONFLICTS_COLLECTION,
    FFF_ORGY_REVIEW_COLLECTION,
    conflict_pairs,
    conflicting_collections,
)

# The confirmed conflict matrix. Each row lists only the partners not already covered by an
# earlier row, so a pair can never be listed twice in reverse order.
EXPECTED_CONFLICTS = {
    "Solo": [
        "MF Only",
        "TF Only",
        "FF Only",
        "Twosome",
        "MMF",
        "FFM",
        "TTF",
        "FFT",
        "FFFM",
        "FFF+",
        "Gangbang",
        "Reverse Gangbang",
        "Orgy",
        "Female Only",
        "Lesbian",
    ],
    "MF Only": [
        "TF Only",
        "FF Only",
        "MMF",
        "FFM",
        "TTF",
        "FFT",
        "FFFM",
        "FFF+",
        "Gangbang",
        "Reverse Gangbang",
        "Orgy",
        "Female Only",
        "Lesbian",
    ],
    "TF Only": [
        "FF Only",
        "MMF",
        "FFM",
        "TTF",
        "FFT",
        "FFFM",
        "FFF+",
        "Gangbang",
        "Reverse Gangbang",
        "Orgy",
        "Female Only",
        "Lesbian",
    ],
    "FF Only": ["MMF", "FFM", "TTF", "FFT", "FFFM", "FFF+", "Gangbang", "Reverse Gangbang", "Orgy"],
    "Twosome": ["MMF", "FFM", "TTF", "FFT", "FFFM", "FFF+", "Gangbang", "Reverse Gangbang", "Orgy"],
    "MMF": [
        "FFM",
        "TTF",
        "FFT",
        "FFFM",
        "FFF+",
        "Gangbang",
        "Reverse Gangbang",
        "Orgy",
        "Female Only",
        "Lesbian",
    ],
    "FFM": ["TTF", "FFT", "FFFM", "FFF+", "Gangbang", "Reverse Gangbang", "Orgy", "Female Only"],
    "TTF": ["FFT", "FFFM", "FFF+", "Gangbang", "Reverse Gangbang", "Orgy", "Female Only", "Lesbian"],
    "FFT": ["FFFM", "FFF+", "Gangbang", "Reverse Gangbang", "Orgy", "Female Only"],
    "FFFM": ["FFF+", "Gangbang", "Female Only"],
    "FFF+": ["Gangbang", "Reverse Gangbang"],
    "Gangbang": ["Reverse Gangbang", "Female Only", "Lesbian"],
    "Reverse Gangbang": ["Female Only"],
}


def _full_title(name: str) -> str:
    return "01: Activity: Lesbian" if name == "Lesbian" else f"01: Composition: {name}"


class _Video(SimpleNamespace):
    def __init__(self, key: int, writers: list[str] | None = None, collections: list[str] | None = None) -> None:
        super().__init__(ratingKey=key, title=f"Video {key}", writers=writers or [], collections=collections or [])


def _collection(title: str, items: list[_Video] | None = None, *, sort: int = 1) -> MagicMock:
    collection = MagicMock(title=title, smart=False, collectionSort=sort)
    collection.items.return_value = list(items or [])
    return collection


def _ctx(*collections: MagicMock) -> MagicMock:
    ctx = MagicMock()
    ctx.section.collections.return_value = list(collections)
    return ctx


def _args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {"config": None, "dry_run": False}
    values.update(overrides)
    return argparse.Namespace(**values)


class TestConflictPairs:
    def test_matches_the_confirmed_matrix_exactly(self) -> None:
        expected = [
            (f"77: Comp Review: {first}/{second}", _full_title(first), _full_title(second))
            for first, partners in EXPECTED_CONFLICTS.items()
            for second in partners
        ]
        actual = [(pair.title, pair.first, pair.second) for pair in conflict_pairs()]

        assert sorted(actual) == sorted(expected)

    def test_has_93_composition_pairs_and_6_lesbian_pairs(self) -> None:
        pairs = conflict_pairs()

        assert len(pairs) == 99
        assert sum(pair.second == "01: Activity: Lesbian" for pair in pairs) == 6
        assert len({frozenset((pair.first, pair.second)) for pair in pairs}) == 99


class TestConflictingCollections:
    def test_looks_up_both_sides_of_each_pair(self) -> None:
        assert "01: Composition: FFFM" in conflicting_collections("01: Composition: FFM")
        assert "01: Composition: FFM" in conflicting_collections("01: Composition: FFFM")
        assert "01: Composition: Solo" in conflicting_collections("01: Activity: Lesbian")
        assert "01: Activity: Lesbian" not in conflicting_collections("01: Composition: FFM")

    def test_is_empty_for_collections_outside_the_taxonomy(self) -> None:
        assert conflicting_collections("01: Prop: Oil") == frozenset()


class TestSyncCompConflicts:
    def test_creates_the_collection_with_every_conflicting_video_once(self) -> None:
        solo_and_female_only = _Video(1)
        triple_conflict = _Video(2)
        compatible = _Video(3)
        solo_lesbian = _Video(4)
        ctx = _ctx(
            _collection("01: Composition: Solo", [solo_and_female_only, triple_conflict, solo_lesbian]),
            _collection("01: Composition: Female Only", [solo_and_female_only, compatible]),
            _collection("01: Composition: FF Only", [compatible]),
            _collection("01: Composition: MMF", [triple_conflict]),
            _collection("01: Activity: Lesbian", [solo_lesbian, compatible]),
        )

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_collection", return_value=3) as create,
        ):
            assert cli.sync_comp_conflicts(_args()) == 0

        create.assert_called_once()
        assert create.call_args.kwargs["title"] == ALL_CONFLICTS_COLLECTION
        assert [video.ratingKey for video in create.call_args.kwargs["items"]] == [1, 2, 4]

    def test_adds_and_removes_members_of_the_existing_collection(self) -> None:
        conflicting, already, resolved = _Video(1), _Video(2), _Video(3)
        target = _collection(ALL_CONFLICTS_COLLECTION, [already, resolved], sort=0)
        ctx = _ctx(
            _collection("01: Composition: MF Only", [conflicting, already, resolved]),
            _collection("01: Composition: MMF", [conflicting, already]),
            target,
        )

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add,
            patch.object(cli, "remove_items", return_value=1) as remove,
            patch.object(cli, "sort_collection_by_title") as sort,
        ):
            assert cli.sync_comp_conflicts(_args(dry_run=True)) == 0

        add.assert_called_once_with(target, [conflicting], dry_run=True)
        remove.assert_called_once_with(target, [resolved], dry_run=True)
        sort.assert_called_once_with(target, dry_run=True)

    def test_does_nothing_when_there_is_no_conflict_and_no_collection(self) -> None:
        ctx = _ctx(_collection("01: Composition: Solo", [_Video(1)]))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_collection") as create,
        ):
            assert cli.sync_comp_conflicts(_args()) == 0

        create.assert_not_called()


class TestSyncFffOrgyReview:
    def test_flags_under_four_writers_unless_one_is_tbd(self) -> None:
        three = _Video(1, writers=["A", "B", "C"])
        none = _Video(2)
        four = _Video(3, writers=["A", "B", "C", "D"])
        tbd = _Video(4, writers=["A", "tbd"])
        not_orgy = _Video(5, writers=["A"])
        stale = _Video(6, writers=["A", "B", "C", "D"])
        target = _collection(FFF_ORGY_REVIEW_COLLECTION, [stale])
        ctx = _ctx(
            _collection("01: Composition: FFF+", [three, none, four, tbd, not_orgy, stale]),
            _collection("01: Composition: Orgy", [three, none, four, tbd, stale]),
            target,
        )

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=2) as add,
            patch.object(cli, "remove_items", return_value=1) as remove,
            patch.object(cli, "sort_collection_by_title"),
        ):
            assert cli.sync_fff_orgy_review(_args()) == 0

        add.assert_called_once_with(target, [three, none], dry_run=False)
        remove.assert_called_once_with(target, [stale], dry_run=False)


class TestCreateCompReviews:
    def test_creates_every_missing_pair_sorted_by_title(self) -> None:
        sources = {title for pair in conflict_pairs() for title in (pair.first, pair.second)}
        existing = _collection("77: Comp Review: Solo/Lesbian")
        ctx = _ctx(*(_collection(title) for title in sources), existing)

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_smart_collection") as create,
        ):
            assert cli.create_comp_reviews(_args()) == 0

        assert create.call_count == 98
        titles = [call.kwargs["title"] for call in create.call_args_list]
        assert "77: Comp Review: Solo/Lesbian" not in titles
        call = create.call_args_list[titles.index("77: Comp Review: Solo/MF Only")]
        assert call.kwargs["sort"] == "titleSort"
        assert call.kwargs["filters"] == {
            "and": [{"collection": "01: Composition: Solo"}, {"collection": "01: Composition: MF Only"}]
        }
        assert call.kwargs["dry_run"] is False

    def test_skips_pairs_whose_source_collection_is_missing(self) -> None:
        ctx = _ctx(_collection("01: Composition: Solo"), _collection("01: Composition: MF Only"))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_smart_collection") as create,
        ):
            assert cli.create_comp_reviews(_args()) == 0

        assert [call.kwargs["title"] for call in create.call_args_list] == ["77: Comp Review: Solo/MF Only"]


def test_new_commands_are_wired_into_the_parser() -> None:
    parser = cli.build_parser()

    for command, func in (
        ("sync-comp-conflicts", cli.sync_comp_conflicts),
        ("sync-fff-orgy-review", cli.sync_fff_orgy_review),
        ("create-comp-reviews", cli.create_comp_reviews),
    ):
        assert parser.parse_args(["collection", command]).func is func
