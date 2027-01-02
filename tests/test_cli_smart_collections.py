"""Smart collections hold no stored memberships, so a Plex `collection` filter naming one
silently matches nothing, and nothing can be added to or removed from one."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Iterable
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from plexadm import cli

SMART = "77: Misc Review: Example Smart"


def _args(**overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {"config": None, "dry_run": False}
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _video(title: str, **overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "title": title,
        "ratingKey": title,
        "writers": [],
        "collections": [],
        "reload": MagicMock(),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _collection(title: str, *, smart: bool = False, members: Iterable[object] = ()) -> SimpleNamespace:
    return SimpleNamespace(title=title, smart=smart, items=MagicMock(return_value=list(members)), addItems=MagicMock())


def _ctx(*collections: SimpleNamespace, results: Iterable[object] = ()) -> MagicMock:
    by_title = {collection.title: collection for collection in collections}
    ctx = MagicMock()
    ctx.collection.side_effect = lambda name: by_title[name]
    ctx.section.collections.return_value = list(collections)
    ctx.search.return_value = list(results)
    return ctx


def _run(handler: Callable[[argparse.Namespace], int], ctx: MagicMock, args: argparse.Namespace) -> MagicMock:
    with (
        patch.object(cli, "build_context", return_value=ctx),
        patch.object(cli, "add_items", return_value=1) as add_items,
    ):
        assert handler(args) == 0
    return add_items


class TestCopyFromSmartSource:
    def test_copies_the_actual_members_missing_from_the_target(self) -> None:
        new = _video("New", isPartialObject=lambda: True)
        present = _video("Present")
        source = _collection(SMART, smart=True, members=[new, present])
        target = _collection("Target", members=[present])
        ctx = _ctx(source, target)

        add_items = _run(cli.copy_collection, ctx, _args(source=SMART, target="Target"))

        add_items.assert_called_once_with(target, [new], dry_run=False)
        # A `collection` filter cannot see a smart collection's members.
        ctx.search.assert_not_called()
        # Listings truncate tag lists, so the lock guard needs the full video.
        new.reload.assert_called_once_with()

    def test_locked_members_are_still_left_alone(self, capsys: pytest.CaptureFixture[str]) -> None:
        locked = _video("Locked Video", collections=["99: LOCKED"])
        free = _video("Free Video")
        target = _collection("Target")
        ctx = _ctx(_collection(SMART, smart=True, members=[locked, free]), target)

        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.copy_collection(_args(source=SMART, target="Target")) == 0

        target.addItems.assert_called_once_with([free])
        assert "2 matches found, 1 collections added." in capsys.readouterr().out


class TestSmartTarget:
    @pytest.mark.parametrize("dry_run", [False, True])
    @pytest.mark.parametrize(
        ("handler", "handler_args"),
        [
            (cli.copy_collection, {"source": "Source", "target": SMART}),
            (cli.copy_studio, {"studio": "Example Studio", "collection": SMART}),
            (cli.add_matching_titles, {"collection": SMART}),
            (cli.add_search_results, {"collection": SMART}),
            (cli.add_writer_matches, {"collection": SMART}),
            (cli.add_writers_file, {"collection": SMART}),
            (cli.remove_matching_titles, {"collection": SMART}),
            (cli.add_duration_collection, {"collection": SMART}),
            (cli.add_orgy_collection, {"collection": SMART}),
            (cli.add_vertical_collection, {"collection": SMART}),
            (cli.sync_unrated, {"collection": SMART}),
            (cli.sync_no_studio, {"collection": SMART}),
            (cli.add_ppv, {"collection": SMART}),
            (cli.sync_lesbian_single_writer, {"collection": SMART}),
            (cli.sync_cumshot_absent, {"collection": SMART}),
            (cli.retarget_writer_ppv, {"old_collection": "Source", "new_collection": SMART}),
            # Videos cannot be removed from a smart collection either, so refuse before adding.
            (cli.retarget_writer_ppv, {"old_collection": SMART, "new_collection": "Source"}),
        ],
    )
    def test_is_a_clear_error_before_anything_is_searched(
        self, handler: Callable[[argparse.Namespace], int], handler_args: dict[str, str], dry_run: bool
    ) -> None:
        ctx = _ctx(_collection("Source"), _collection(SMART, smart=True))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            pytest.raises(ValueError, match="is a smart collection"),
        ):
            handler(_args(dry_run=dry_run, **handler_args))

        ctx.search.assert_not_called()
        ctx.all_videos.assert_not_called()


class TestSmartFixedNameTarget:
    """Commands whose target is a built-in collection name rather than an argument."""

    def test_add_solo(self) -> None:
        ctx = _ctx(_collection(cli.SOLO_COLLECTION, smart=True))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "read_writer_file", return_value=["Example Writer"]),
            pytest.raises(ValueError, match="is a smart collection"),
        ):
            cli.add_solo(_args(file="writers.txt"))

        ctx.search.assert_not_called()

    def test_add_studio_headcount(self) -> None:
        targets = [
            _collection(cli.composition_collection(name), smart=name == "Orgy")
            for name in ("FFM", "FFFM", "Reverse Gangbang", "Orgy")
        ]
        ctx = _ctx(*targets)

        with (
            patch.object(cli, "build_context", return_value=ctx),
            pytest.raises(ValueError, match="is a smart collection"),
        ):
            cli.add_studio_headcount(_args(studio="Example Studio"))

        ctx.search.assert_not_called()

    @pytest.mark.parametrize(
        ("handler", "target", "sources"),
        [
            (cli.sync_fff_orgy_review, cli.FFF_ORGY_REVIEW_COLLECTION, ("FFF+", "Orgy")),
            (cli.sync_comp_conflicts, cli.ALL_CONFLICTS_COLLECTION, ("Solo", "FFM")),
        ],
    )
    def test_review_sync_fails_before_reading_its_sources(
        self, handler: Callable[[argparse.Namespace], int], target: str, sources: tuple[str, str]
    ) -> None:
        members = [_collection(cli.composition_collection(name)) for name in sources]
        ctx = _ctx(_collection(target, smart=True), *members)

        with (
            patch.object(cli, "build_context", return_value=ctx),
            pytest.raises(ValueError, match="is a smart collection"),
        ):
            handler(_args(dry_run=True))

        for source in members:
            source.items.assert_not_called()

    def test_single_writer_review_fails_before_searching(self) -> None:
        ctx = _ctx(_collection("70: Example Review", smart=True))

        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.sync_single_writer_no_composition(_args(collection="70: Example Review")) == 1

        ctx.search.assert_not_called()

    def test_multi_writer_review_fails_before_searching(self) -> None:
        ctx = _ctx(_collection("70: Example Review", smart=True))

        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.sync_multi_writer_no_composition(_args(collection="70: Example Review")) == 1

        ctx.search.assert_not_called()


class TestAddSearchExclusions:
    def _search(self, ctx: MagicMock, **overrides: object) -> MagicMock:
        values: dict[str, object] = {
            "collection": "Target",
            "pattern": ["example"],
            "exclude_collection": None,
            "exclude_collection_prefix": None,
        }
        values.update(overrides)
        return _run(cli.add_search_results, ctx, _args(**values))

    @pytest.mark.parametrize(
        "exclusion", [{"exclude_collection": [SMART]}, {"exclude_collection_prefix": ["77: Misc Review:"]}]
    )
    def test_members_of_an_excluded_smart_collection_are_skipped(self, exclusion: dict[str, list[str]]) -> None:
        member, other = _video("Member"), _video("Other")
        target = _collection("Target")
        ctx = _ctx(target, _collection(SMART, smart=True, members=[member]), results=[member, other])

        add_items = self._search(ctx, **exclusion)

        add_items.assert_called_once_with(target, [other], dry_run=False)
        assert {"collection!": SMART} not in ctx.search.call_args.kwargs["filters"]["and"]

    def test_excluded_regular_collection_stays_a_plex_filter(self) -> None:
        regular = _collection("Regular")
        ctx = _ctx(_collection("Target"), regular)

        self._search(ctx, exclude_collection=["Regular"])

        assert {"collection!": "Regular"} in ctx.search.call_args.kwargs["filters"]["and"]
        regular.items.assert_not_called()

    def test_unknown_excluded_collection_is_not_silently_ignored(self) -> None:
        ctx = _ctx(_collection("Target"))

        with patch.object(cli, "build_context", return_value=ctx), pytest.raises(KeyError):
            self._search(ctx, exclude_collection=["No Such Collection"])

        ctx.search.assert_not_called()


class TestUserSuppliedFilters:
    @pytest.mark.parametrize(
        "filters",
        [
            {"collection": SMART},
            {"collection!": SMART.lower()},
            {"or": [{"studio": "Example Studio"}, {"and": [{"collection=": ["Regular", SMART]}]}]},
        ],
    )
    def test_add_duration_rejects_a_filter_naming_a_smart_collection(self, filters: dict[str, object]) -> None:
        ctx = _ctx(_collection("Target"), _collection(SMART, smart=True), _collection("Regular"))
        args = _args(collection="Target", max_duration_ms=None, min_duration_ms=1, filters=json.dumps(filters))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            pytest.raises(ValueError, match="smart collection"),
        ):
            cli.add_duration_collection(args)

        ctx.search.assert_not_called()

    def test_add_duration_accepts_a_filter_naming_a_regular_collection(self) -> None:
        ctx = _ctx(_collection("Target"), _collection("Regular"))
        filters = json.dumps({"collection!": "Regular"})

        _run(
            cli.add_duration_collection,
            ctx,
            _args(collection="Target", max_duration_ms=None, min_duration_ms=1, filters=filters),
        )

        assert {"collection!": "Regular"} in ctx.search.call_args.kwargs["filters"]["and"]

    def test_clone_rejects_an_added_filter_naming_a_smart_collection(self) -> None:
        source = _collection("Source", smart=True)
        source.filters = lambda: {"filters": {}, "sort": "titleSort"}
        ctx = _ctx(source, _collection(SMART, smart=True))
        args = _args(source="Source", target="Clone", add_filter=json.dumps({"collection": SMART}))

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_smart_collection") as create,
            pytest.raises(ValueError, match="smart collection"),
        ):
            cli.clone_smart_collection(args)

        create.assert_not_called()
