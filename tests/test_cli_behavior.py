from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from plexadm import cli


def _args(**overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {"config": None, "dry_run": False}
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _video(title: str, **overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "title": title,
        "ratingKey": title,
        "writers": [],
        "studio": None,
        "collections": [],
        "locations": [],
        "reload": MagicMock(),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TestSmallHelpers:
    def test_context_and_matching_helpers(self, capsys: pytest.CaptureFixture[str]) -> None:
        args = _args(config="plex.yaml")
        video = _video("Writer A - Example (Scene #1)", writers=["Writer A"])

        with patch.object(cli.PlexContext, "from_config", return_value="context") as from_config:
            assert cli.build_context(args) == "context"

        from_config.assert_called_once_with("plex.yaml")
        cli.print_title(video)
        assert capsys.readouterr().out == "Title: Writer A - Example (Scene #1)\n"
        assert cli.is_scene(video) is True
        assert cli.video_matches_text(video, "example") is True
        assert cli.video_matches_text(video, "writer a", startswith=True) is True
        assert cli.video_matches_text(video, "example", startswith=True) is False
        assert cli.video_has_exact_writer(video, "writer a") is True
        assert cli.video_has_exact_writer(video, "Writer") is False


class TestWatchAllHandlers:
    def test_writer_handler_matches_exact_names_and_marks_only_unwatched(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        match = _video("Writer A - Match", writers=["WRITER A"], viewCount=0)
        already_watched = _video("Writer B - Watched", writers=["Writer B"], viewCount=1)
        unrelated = _video("Writer A - Partial", writers=["Writer Alpha"], viewCount=0)
        ctx = MagicMock()
        ctx.all_videos.return_value = [match, already_watched, unrelated]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "mark_watched") as mark_watched,
        ):
            assert cli.mark_watched_for_writers(_args(writers=["writer a", "Writer B"])) == 0

        mark_watched.assert_called_once_with(match, dry_run=False)
        assert match.reload.call_count == 1
        output = capsys.readouterr().out
        assert "Title: Writer A - Match" in output
        assert "Marked 1 of 2 matching videos as watched (1 already watched)" in output

    @pytest.mark.parametrize("kind", ["regular", "smart"])
    def test_collection_handler_marks_current_members(self, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
        unwatched = _video("Unwatched", viewCount=0)
        watched = _video("Watched", viewCount=1)
        collection = SimpleNamespace(title=f"{kind} collection", items=MagicMock(return_value=[unwatched, watched]))
        ctx = MagicMock()
        ctx.collection.return_value = collection

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "mark_watched") as mark_watched,
        ):
            assert cli.mark_watched_for_collection(_args(collection=collection.title)) == 0

        ctx.collection.assert_called_once_with(collection.title)
        collection.items.assert_called_once_with()
        mark_watched.assert_called_once_with(unwatched, dry_run=False)
        assert (
            f"Marked 1 of 2 videos in collection '{kind} collection' as watched (1 already watched)"
            in capsys.readouterr().out
        )


class TestCollectionHandlers:
    def test_add_matching_titles_skips_scenes_and_existing_members(self, capsys: pytest.CaptureFixture[str]) -> None:
        collection = SimpleNamespace(title="Target")
        needed = _video("Writer A - Wanted")
        existing = _video("Writer B - Wanted")
        scene = _video("Writer C - Wanted (Scene #1)")
        unrelated = _video("Writer D - Other")
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.all_videos.return_value = [needed, existing, scene, unrelated]
        args = _args(collection="Target", pattern="wanted", startswith=False, skip_scenes=True, dry_run=True)

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial") as reload_item,
            patch.object(cli, "has_collection", side_effect=lambda video, _title: video is existing),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.add_matching_titles(args) == 0

        assert reload_item.call_args_list == [call(needed, force=True), call(existing, force=True)]
        add_items.assert_called_once_with(collection, [needed], dry_run=True)
        output = capsys.readouterr().out
        assert "2 matches found, 1 collections added" in output
        assert "dry run" in output

    def test_add_writer_matches_requires_an_exact_writer(self) -> None:
        collection = SimpleNamespace(title="Target")
        exact = _video("Writer A - Exact", writers=["WRITER A"])
        partial = _video("Writer A - Partial", writers=["Writer Alpha"])
        existing = _video("Writer A - Existing", writers=["Writer A"])
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.all_videos.return_value = [exact, partial, existing, _video("Writer B - Other")]
        args = _args(collection="Target", pattern="Writer A")

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "has_collection", side_effect=lambda video, _title: video is existing),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.add_writer_matches(args) == 0

        add_items.assert_called_once_with(collection, [exact], dry_run=False)

    @pytest.mark.parametrize(
        ("handler", "handler_args", "expected_filters"),
        [
            (
                cli.copy_collection,
                _args(source="Source", target="Target"),
                {"and": [{"collection": "Source"}, {"collection!": "Target"}]},
            ),
            (
                cli.copy_studio,
                _args(studio="Example Studio", collection="Target"),
                {"and": [{"studio": "Example Studio"}, {"collection!": "Target"}]},
            ),
        ],
    )
    def test_copy_handlers_build_filters_and_add_results(
        self,
        handler: Callable[[argparse.Namespace], int],
        handler_args: argparse.Namespace,
        expected_filters: dict[str, object],
    ) -> None:
        source = SimpleNamespace(title="Source")
        target = SimpleNamespace(title="Target")
        result = _video("Writer A - Example")
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: source if title == "Source" else target
        ctx.search.return_value = [result]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert handler(handler_args) == 0  # type: ignore[operator]

        ctx.search.assert_called_once_with(filters=expected_filters, reload=True)
        add_items.assert_called_once_with(target, [result], dry_run=False)

    @pytest.mark.parametrize(
        ("handler", "handler_args"),
        [
            (cli.copy_studio, _args(studio="Example Studio", collection="01: Composition: FFM")),
            (
                cli.add_search_results,
                _args(
                    collection="01: Composition: FFM",
                    pattern="ffm",
                    exclude_collection=None,
                    exclude_collection_prefix=None,
                ),
            ),
        ],
    )
    def test_heuristic_rules_skip_videos_with_a_conflicting_composition(
        self,
        handler: Callable[[argparse.Namespace], int],
        handler_args: argparse.Namespace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PLEXADM_COMP_CONFLICT_GUARD", "1")
        # Real bug found live: a studio rule re-added FFM to FFFM scenes right after FFM had
        # been removed from them by hand.
        target = SimpleNamespace(title="01: Composition: FFM")
        conflicting = _video("Four Performers", collections=["01: Composition: FFFM"])
        clean = _video("Three Performers", collections=["01: Activity: Lesbian"])
        ctx = MagicMock()
        ctx.collection.return_value = target
        ctx.search.return_value = [conflicting, clean]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert handler(handler_args) == 0

        add_items.assert_called_once_with(target, [clean], dry_run=False)
        assert "Not adding 'Four Performers' to '01: Composition: FFM'" in capsys.readouterr().out

    def test_conflict_guard_is_off_unless_switched_on(self) -> None:
        target = SimpleNamespace(title="01: Composition: FFM")
        conflicting = _video("Four Performers", collections=["01: Composition: FFFM"])
        ctx = MagicMock()
        ctx.collection.return_value = target
        ctx.search.return_value = [conflicting]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.copy_studio(_args(studio="Example Studio", collection=target.title)) == 0

        add_items.assert_called_once_with(target, [conflicting], dry_run=False)

    def test_copy_collection_still_adds_over_a_conflicting_composition(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PLEXADM_COMP_CONFLICT_GUARD", "1")
        # Deliberate: Female Only copies into Lesbian even for Solo videos, so that the
        # contradiction shows up in the comp review collections.
        source = SimpleNamespace(title="01: Composition: Female Only")
        target = SimpleNamespace(title="01: Activity: Lesbian")
        solo = _video("Solo And Female Only", collections=["01: Composition: Solo"])
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: source if title == source.title else target
        ctx.search.return_value = [solo]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.copy_collection(_args(source=source.title, target=target.title)) == 0

        add_items.assert_called_once_with(target, [solo], dry_run=False)

    @pytest.mark.parametrize(
        ("writer_count", "compositions"),
        [
            (2, ["FFM"]),
            (3, ["FFFM", "Reverse Gangbang", "Orgy"]),
            (4, ["Reverse Gangbang", "Orgy"]),
            (5, ["Reverse Gangbang", "Orgy"]),
        ],
    )
    def test_studio_headcount_picks_compositions_from_the_writer_count(
        self, writer_count: int, compositions: list[str]
    ) -> None:
        video = _video("Scene", writers=[f"Writer {number}" for number in range(writer_count)])
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: SimpleNamespace(title=title)
        ctx.search.return_value = [video]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", side_effect=lambda _c, videos, **_k: len(videos)) as add_items,
        ):
            assert cli.add_studio_headcount(_args(studio="Example Studio")) == 0

        ctx.search.assert_called_once_with(filters={"studio": "Example Studio"}, reload=True)
        added = {c.args[0].title for c in add_items.call_args_list if c.args[1]}
        assert added == {f"01: Composition: {name}" for name in compositions}

    def test_studio_headcount_skips_members_and_reports_placeholder_writers(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        member = _video("Already Tagged", writers=["A", "B"], collections=["01: Composition: FFM"])
        unidentified = _video("Placeholder Credit", writers=["A", "tbd"])
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: SimpleNamespace(title=title)
        ctx.search.return_value = [member, unidentified]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=0) as add_items,
        ):
            assert cli.add_studio_headcount(_args(studio="Example Studio")) == 0

        ffm = next(c for c in add_items.call_args_list if c.args[0].title == "01: Composition: FFM")
        assert ffm.args[1] == [unidentified]
        assert "1 with a TBD writer: Placeholder Credit" in capsys.readouterr().out

    def test_studio_headcount_fails_on_missing_credits_after_tagging_the_rest(self) -> None:
        # The studio's filenames name every model, so fewer than two writers is bad data.
        single = _video("One Credit", writers=["A"])
        uncredited = _video("No Credits", writers=[])
        valid = _video("Two Credits", writers=["A", "B"])
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: SimpleNamespace(title=title)
        ctx.search.return_value = [single, uncredited, valid]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            pytest.raises(ValueError) as error,
        ):
            cli.add_studio_headcount(_args(studio="Example Studio"))

        assert [c.args[1] for c in add_items.call_args_list if c.args[1]] == [[valid]]
        assert "2 'Example Studio' video(s) credit fewer than 2 writers" in str(error.value)
        assert "'One Credit' (1 writer)" in str(error.value)
        assert "'No Credits' (0 writers)" in str(error.value)

    def test_remove_matching_titles_only_removes_current_members(self) -> None:
        collection = SimpleNamespace(title="Target")
        member = _video("Writer A - Remove Me")
        outsider = _video("Writer B - Remove Me")
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.all_videos.return_value = [member, outsider, _video("Writer C - Keep")]
        args = _args(collection="Target", pattern="remove")

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "has_collection", side_effect=lambda video, _title: video is member),
            patch.object(cli, "remove_items", return_value=1) as remove_items,
        ):
            assert cli.remove_matching_titles(args) == 0

        remove_items.assert_called_once_with(collection, [member], dry_run=False)

    def test_add_orgy_uses_writer_count_threshold(self) -> None:
        collection = SimpleNamespace(title="Group")
        match = _video("Group Example", writers=["Writer A", "Writer B", "Writer C"])
        below = _video("Pair Example", writers=["Writer A", "Writer B"])
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.search.return_value = [match, below]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.add_orgy_collection(_args(collection="Group", min_writers=3)) == 0

        add_items.assert_called_once_with(collection, [match], dry_run=False)

    def test_add_vertical_uses_first_media_dimensions(self) -> None:
        collection = SimpleNamespace(title="Vertical")
        vertical = _video("Portrait", media=[SimpleNamespace(width=1080, height=1920)])
        landscape = _video("Landscape", media=[SimpleNamespace(width=1920, height=1080)])
        missing = _video("No Media", media=[])
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.search.return_value = [vertical, landscape, missing]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert cli.add_vertical_collection(_args(collection="Vertical")) == 0

        add_items.assert_called_once_with(collection, [vertical], dry_run=False)

    def test_add_duration_reports_each_matching_video(self, capsys: pytest.CaptureFixture[str]) -> None:
        collection = SimpleNamespace(title="Short")
        matching = _video("Short Example")
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.search.return_value = [matching]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
        ):
            assert (
                cli.add_duration_collection(
                    _args(
                        collection="Short",
                        max_duration_ms=60_000,
                        min_duration_ms=None,
                        filters=None,
                    )
                )
                == 0
            )

        add_items.assert_called_once_with(collection, [matching], dry_run=False)
        assert "'Short Example' needs to be added to 'Short'" in capsys.readouterr().out

    def test_sync_unrated_adds_unrated_and_removes_rated_members(self) -> None:
        collection = SimpleNamespace(title="Unrated")
        unrated_video = _video("Unrated Example")
        rated_video = _video("Rated Example")
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.search.side_effect = [[unrated_video], [rated_video]]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
        ):
            assert cli.sync_unrated(_args(collection="Unrated")) == 0

        assert ctx.search.call_args_list == [
            call(filters={"and": [{"userRating": -1}, {"collection!": "Unrated"}]}, reload=True),
            call(filters={"and": [{"userRating>>": 0}, {"collection=": "Unrated"}]}, reload=True),
        ]
        add_items.assert_called_once_with(collection, [unrated_video], dry_run=False)
        remove_items.assert_called_once_with(collection, [rated_video], dry_run=False)

    def test_sync_no_studio_reports_new_members(self, capsys: pytest.CaptureFixture[str]) -> None:
        collection = SimpleNamespace(title="No Studio")
        new_member = _video("Missing Studio")
        ctx = MagicMock()
        ctx.collection.return_value = collection
        ctx.search.side_effect = [[new_member], []]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "has_collection", return_value=False),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=0),
        ):
            assert cli.sync_no_studio(_args(collection="No Studio")) == 0

        add_items.assert_called_once_with(collection, [new_member], dry_run=False)
        assert "'Missing Studio' needs to be added to 'No Studio'" in capsys.readouterr().out

    def test_lock_collection_titles_counts_successful_locks(self, capsys: pytest.CaptureFixture[str]) -> None:
        first = _video("First")
        second = _video("Second")
        collection = MagicMock(title="Target")
        collection.items.return_value = [first, second]
        ctx = MagicMock()
        ctx.collection.return_value = collection

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial") as reload_item,
            patch.object(cli, "lock_title_and_sort_title", side_effect=[True, False]) as lock,
        ):
            assert cli.lock_collection_titles(_args(collection="Target", dry_run=True)) == 0

        assert reload_item.call_args_list == [call(first, force=True), call(second, force=True)]
        assert lock.call_args_list == [call(first, dry_run=True), call(second, dry_run=True)]
        assert "1 of 2 items" in capsys.readouterr().out

    def test_rename_categories_skips_composition_by_default(self, capsys: pytest.CaptureFixture[str]) -> None:
        activity = SimpleNamespace(title="Old Activity")
        composition = SimpleNamespace(title="Old Composition")
        ctx = MagicMock()
        ctx.section.collections.return_value = [activity, composition]
        renames = {
            "Missing": "New Missing",
            "Old Activity": "New Activity",
            "Old Composition": "New Composition",
            "Same": "Same",
        }

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch("plexadm.stash_backfill_tags._EXISTING_CATEGORY_RENAMES", renames),
            patch("plexadm.stash_backfill_tags.COMPOSITION_COLLECTIONS", {"Old Composition"}),
            patch.object(cli, "rename_collection") as rename_collection,
        ):
            assert cli.rename_categories(_args(include_composition=False)) == 0

        rename_collection.assert_called_once_with(activity, "New Activity", dry_run=False)
        assert "1 composition collections skipped" in capsys.readouterr().out

    def test_sync_review_collections_add_and_remove_expected_members(self) -> None:
        target = SimpleNamespace(title="Review")
        matching = _video("Single", writers=["Writer A"], ratingKey="1")
        already = _video("Already", writers=["Writer B"], ratingKey="2", collections=["Review"])
        stale = _video("Stale", ratingKey="3")
        ctx = MagicMock()
        ctx.collection.return_value = target
        ctx.search.side_effect = [[matching, already], [already, stale]]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "has_collection", side_effect=lambda video, _title: video is already),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
        ):
            assert cli.sync_lesbian_single_writer(_args(collection="Review")) == 0

        add_items.assert_called_once_with(target, [matching], dry_run=False)
        remove_items.assert_called_once_with(target, [stale], dry_run=False)

    def test_sync_cumshot_absent_removes_newly_excluded_members(self) -> None:
        target = SimpleNamespace(title="Review")
        missing = _video("Missing")
        excluded = _video("Excluded", collections=["Excluded Category"])
        retained = _video("Retained", collections=["Review"])
        ctx = MagicMock()
        ctx.collection.return_value = target
        ctx.search.side_effect = [[missing], [excluded, retained]]

        with (
            patch.object(cli, "_cumshot_absent_exclusion_names", return_value={"Excluded Category"}),
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
        ):
            assert cli.sync_cumshot_absent(_args(collection="Review")) == 0

        add_items.assert_called_once_with(target, [missing], dry_run=False)
        remove_items.assert_called_once_with(target, [excluded], dry_run=False)

    @pytest.mark.parametrize(
        ("prefix", "expected_names"),
        [
            (
                "01: Composition:",
                {"01: Composition: Solo", "01: Composition: Twosome", "01: Category: Non-Sexual"},
            ),
            (
                "01: Hair:",
                {"01: Hair: Black", "01: Hair: Teal", "01: Category: Non-Sexual"},
            ),
        ],
    )
    def test_sync_missing_taxonomy_reviews_reconciles_dynamic_prefix_memberships(
        self,
        prefix: str,
        expected_names: set[str],
    ) -> None:
        target = SimpleNamespace(title="Review", smart=False, items=MagicMock(return_value=[_video("Stale")]))
        matching = _video("Matching")
        category_collections = [SimpleNamespace(title=name) for name in expected_names]
        unrelated = SimpleNamespace(title="01: Activity: Lesbian")
        ctx = MagicMock()
        ctx.section.collections.return_value = [*category_collections, unrelated, target]
        ctx.search.return_value = [matching]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
            patch.object(cli, "sort_collection_by_title"),
        ):
            assert (
                cli._sync_missing_category_collection(
                    ctx,
                    title="Review",
                    category_prefix=prefix,
                    additional_exclusions={cli.NON_SEXUAL_COLLECTION},
                    dry_run=False,
                )
                == 0
            )

        filters = ctx.search.call_args.kwargs["filters"]["and"]
        assert {item["collection!"] for item in filters} == expected_names
        ctx.search.assert_called_once_with(
            filters={"and": [{"collection!": name} for name in sorted(expected_names)]}, reload=True
        )
        add_items.assert_called_once_with(target, [matching], dry_run=False)
        remove_items.assert_called_once_with(target, [target.items.return_value[0]], dry_run=False)

    def test_sync_no_composition_recreates_smart_target_as_manual(self) -> None:
        old_smart = SimpleNamespace(
            title=cli.NO_COMPOSITION_REVIEW_COLLECTION,
            smart=True,
            items=MagicMock(return_value=[_video("Old match")]),
        )
        matching = _video("New match")
        composition = SimpleNamespace(title="01: Composition: Solo")
        nonsexual = SimpleNamespace(title="01: Category: Non-Sexual")
        ctx = MagicMock()
        ctx.section.collections.return_value = [composition, nonsexual, old_smart]
        ctx.search.return_value = [matching]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "has_collection", return_value=False),
            patch.object(cli, "delete_collection") as delete_collection,
            patch.object(cli, "create_collection", return_value=1) as create_collection,
        ):
            assert cli.sync_no_composition(_args(collection=cli.NO_COMPOSITION_REVIEW_COLLECTION)) == 0

        delete_collection.assert_called_once_with(old_smart, dry_run=False)
        create_collection.assert_called_once_with(
            ctx.section,
            title=cli.NO_COMPOSITION_REVIEW_COLLECTION,
            items=[matching],
            dry_run=False,
        )

    def test_sync_no_composition_refuses_to_replace_smart_collection_with_locked_members(self) -> None:
        locked = _video("Locked", collections=[cli.LOCKED_COLLECTION])
        old_smart = SimpleNamespace(
            title=cli.NO_COMPOSITION_REVIEW_COLLECTION,
            smart=True,
            items=MagicMock(return_value=[locked]),
        )
        ctx = MagicMock()
        ctx.section.collections.return_value = [SimpleNamespace(title="01: Category: Non-Sexual"), old_smart]
        ctx.search.return_value = []

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "delete_collection") as delete_collection,
            patch.object(cli, "create_collection") as create_collection,
        ):
            assert cli.sync_no_composition(_args(collection=cli.NO_COMPOSITION_REVIEW_COLLECTION)) == 1

        delete_collection.assert_not_called()
        create_collection.assert_not_called()

    def test_sync_single_writer_no_composition_holds_only_one_writer_videos(self) -> None:
        stale = _video("Stale", writers=["A"])
        target = SimpleNamespace(title=cli.SINGLE_WRITER_COLLECTION, smart=False, items=MagicMock(return_value=[stale]))
        single = _video("Single", writers=["A"])
        several = _video("Several", writers=["A", "B"])
        nobody = _video("Nobody")
        ctx = MagicMock()
        ctx.section.collections.return_value = [
            SimpleNamespace(title="01: Composition: Solo"),
            SimpleNamespace(title=cli.NON_SEXUAL_COLLECTION),
            target,
        ]
        ctx.search.return_value = [single, several, nobody]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
            patch.object(cli, "sort_collection_by_title"),
        ):
            assert cli.sync_single_writer_no_composition(_args(collection=cli.SINGLE_WRITER_COLLECTION)) == 0

        ctx.search.assert_called_once_with(
            filters={
                "and": [
                    {"collection!": "01: Category: Non-Sexual"},
                    {"collection!": "01: Composition: Solo"},
                ]
            },
            reload=True,
        )
        add_items.assert_called_once_with(target, [single], dry_run=False)
        remove_items.assert_called_once_with(target, [stale], dry_run=False)

    def test_sync_single_writer_no_composition_never_replaces_a_smart_collection(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        smart = SimpleNamespace(title=cli.SINGLE_WRITER_COLLECTION, smart=True, items=MagicMock(return_value=[]))
        ctx = MagicMock()
        ctx.section.collections.return_value = [smart]
        ctx.search.return_value = [_video("Single", writers=["A"])]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "delete_collection") as delete_collection,
            patch.object(cli, "create_collection") as create_collection,
        ):
            assert cli.sync_single_writer_no_composition(_args(collection=cli.SINGLE_WRITER_COLLECTION)) == 1

        delete_collection.assert_not_called()
        create_collection.assert_not_called()
        assert "Rename it first" in capsys.readouterr().out

    def test_sync_multi_writer_no_composition_holds_only_videos_with_two_or_more_writers(self) -> None:
        stale = _video("Stale", writers=["A"])
        target = SimpleNamespace(title=cli.MULTI_WRITER_COLLECTION, smart=False, items=MagicMock(return_value=[stale]))
        single = _video("Single", writers=["A"])
        pair = _video("Pair", writers=["A", "B"])
        trio = _video("Trio", writers=["A", "B", "C"])
        nobody = _video("Nobody")
        ctx = MagicMock()
        ctx.section.collections.return_value = [
            SimpleNamespace(title="01: Composition: Solo"),
            SimpleNamespace(title=cli.NON_SEXUAL_COLLECTION),
            target,
        ]
        ctx.search.return_value = [single, pair, trio, nobody]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=2) as add_items,
            patch.object(cli, "remove_items", return_value=1) as remove_items,
            patch.object(cli, "sort_collection_by_title"),
        ):
            assert cli.sync_multi_writer_no_composition(_args(collection=cli.MULTI_WRITER_COLLECTION)) == 0

        ctx.search.assert_called_once_with(
            filters={
                "and": [
                    {"collection!": "01: Category: Non-Sexual"},
                    {"collection!": "01: Composition: Solo"},
                ]
            },
            reload=True,
        )
        add_items.assert_called_once_with(target, [pair, trio], dry_run=False)
        remove_items.assert_called_once_with(target, [stale], dry_run=False)

    def test_sync_multi_writer_no_composition_never_replaces_a_smart_collection(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        smart = SimpleNamespace(title=cli.MULTI_WRITER_COLLECTION, smart=True, items=MagicMock(return_value=[]))
        ctx = MagicMock()
        ctx.section.collections.return_value = [smart]
        ctx.search.return_value = [_video("Pair", writers=["A", "B"])]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "delete_collection") as delete_collection,
            patch.object(cli, "create_collection") as create_collection,
        ):
            assert cli.sync_multi_writer_no_composition(_args(collection=cli.MULTI_WRITER_COLLECTION)) == 1

        delete_collection.assert_not_called()
        create_collection.assert_not_called()
        assert "Rename it first" in capsys.readouterr().out

    def test_sync_no_hair_color_points_indie_smart_collection_at_manual_base(self) -> None:
        base = SimpleNamespace(
            title=cli.NO_HAIR_COLOR_REVIEW_COLLECTION,
            smart=False,
            items=MagicMock(return_value=[]),
        )
        indie = SimpleNamespace(
            title=cli.NO_HAIR_COLOR_INDIE_COLLECTION,
            smart=True,
            filters=MagicMock(return_value={"filters": {"and": [{"collection!": "old"}]}, "sort": "titleSort"}),
            items=MagicMock(return_value=[]),
        )
        ctx = MagicMock()
        ctx.section.collections.return_value = [
            base,
            indie,
            SimpleNamespace(title="01: Hair: Black"),
            SimpleNamespace(title="01: Category: Non-Sexual"),
        ]
        ctx.search.return_value = []

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "collection_filter_key", return_value="manual-base-filter-id"),
            patch.object(cli, "sort_collection_by_title"),
            patch.object(cli, "update_smart_collection_filters") as update_filters,
        ):
            assert cli.sync_no_hair_color(_args(collection=cli.NO_HAIR_COLOR_REVIEW_COLLECTION)) == 0

        update_filters.assert_called_once_with(
            indie,
            section=ctx.section,
            sort="titleSort",
            filters={"and": [{"collection": "manual-base-filter-id"}, {"studio": "Independent"}]},
            dry_run=False,
        )


class TestStudioAndWriterHandlers:
    def test_set_studio_for_title_matches_handles_validation_and_existing_values(self) -> None:
        unrelated = _video("Writer B - Other")
        wrong_writer = _video("Writer A - Wrong Writer", writers=["Writer B"])
        scene = _video("Writer A - Feature (Scene #1)", writers=["Writer A"])
        blank = _video("Writer A - Blank", writers=["Writer A"])
        same = _video("Writer A - Same", writers=["Writer A"], studio="New Studio")
        other = _video("Writer A - Other", writers=["Writer A"], studio="Old Studio")
        ctx = MagicMock()
        ctx.all_videos.return_value = [unrelated, wrong_writer, scene, blank, same, other]
        args = _args(pattern="Writer A", studio="New Studio", require_writer=True, skip_scenes=True)

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "set_studio", return_value=True) as set_studio,
        ):
            assert cli.set_studio_for_title_matches(args) == 0

        set_studio.assert_called_once_with(blank, "New Studio", dry_run=False)

    def test_set_independent_requires_title_and_exact_writer_and_skips_scenes(self) -> None:
        exact = _video("Writer A - Exact", writers=["Writer A"])
        wrong = _video("Writer A - Wrong", writers=["Writer B"])
        scene = _video("Writer A - Scene (Scene #1)", writers=["Writer A"])
        unrelated = _video("Writer B - Other", writers=["Writer B"])
        ctx = MagicMock()
        ctx.search.return_value = [exact, wrong, scene, unrelated]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "read_writer_file", return_value=["Writer A"]),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "set_studio", return_value=True) as set_studio,
        ):
            assert cli.set_independent_for_writers_file(_args(file="writers.txt")) == 0

        set_studio.assert_called_once_with(exact, cli.INDEPENDENT_STUDIO, dry_run=False)

    def test_rename_studio_updates_every_exact_match(self) -> None:
        first = _video("First")
        second = _video("Second")
        ctx = MagicMock()
        ctx.search.return_value = [first, second]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "set_studio", side_effect=[True, False]) as set_studio,
        ):
            assert cli.rename_studio(_args(old="Old", new="New", dry_run=True)) == 0

        ctx.search.assert_called_once_with(studio__exact="Old", sort="titleSort", reload=True)
        assert set_studio.call_args_list == [call(first, "New", dry_run=True), call(second, "New", dry_run=True)]

    def test_set_writers_from_titles_adds_all_title_writers_when_any_are_missing(self) -> None:
        changed = _video("Writer A, Writer B - Example")
        complete = _video("Writer C - Complete")
        ctx = MagicMock()
        ctx.all_videos.return_value = [changed, complete]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "missing_title_writers", side_effect=[["Writer B"], []]),
            patch.object(cli, "writers_from_title", return_value=["Writer A", "Writer B"]),
            patch.object(cli, "add_writer", return_value=True) as add_writer,
        ):
            assert cli.set_writers_from_titles(_args()) == 0

        add_writer.assert_called_once_with(changed, ["Writer A", "Writer B"], dry_run=False)

    def test_set_writers_and_sync_runs_both_steps(self) -> None:
        args = _args()
        with (
            patch.object(cli, "set_writers_from_titles", return_value=0) as set_writers,
            patch.object(cli, "sync_smart_collections", return_value=7) as sync,
        ):
            assert cli.set_writers_and_sync(args) == 7

        set_writers.assert_called_once_with(args)
        sync.assert_called_once_with(args)

    def test_rename_writer_replaces_title_and_writer_for_every_match(self) -> None:
        video = _video("Alice, TBD - Example", writers=["Alice", "TBD"])
        ctx = MagicMock()
        ctx.search.return_value = [video]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "rename_title") as rename_title,
            patch.object(cli, "remove_writer") as remove_writer,
            patch.object(cli, "add_writer", return_value=True) as add_writer,
        ):
            assert cli.rename_writer(_args(old="TBD", new="Bob")) == 0

        ctx.search.assert_called_once_with(filters={"writer": "TBD"}, reload=True)
        rename_title.assert_called_once_with(video, "Alice, Bob - Example", dry_run=False)
        remove_writer.assert_called_once_with(video, ["TBD"], dry_run=False)
        add_writer.assert_called_once_with(video, ["Bob"], dry_run=False)

    def test_rename_writer_reloads_between_remove_and_add_so_add_does_not_resurrect_old(self) -> None:
        # Real bug found live: plexapi's addWriter rebuilds the full tag list from the
        # object's locally cached `writers` property. Without a reload between
        # remove_writer and add_writer, that cache still holds OLD (removeWriter's edit
        # call doesn't refresh it), so add_writer would resend OLD alongside NEW and
        # silently undo the removal.
        video = _video("Alice, TBD - Example", writers=["Alice", "TBD"])
        ctx = MagicMock()
        ctx.search.return_value = [video]
        manager = MagicMock()

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "rename_title"),
            patch.object(cli, "remove_writer", new=manager.remove_writer),
            patch.object(cli, "add_writer", new=manager.add_writer),
        ):
            manager.add_writer.return_value = True
            video.reload = manager.reload
            assert cli.rename_writer(_args(old="TBD", new="Bob")) == 0

        assert [call[0] for call in manager.mock_calls] == ["remove_writer", "reload", "add_writer"]

    def test_rename_writer_skips_reload_in_dry_run(self) -> None:
        video = _video("Alice, TBD - Example", writers=["Alice", "TBD"])
        ctx = MagicMock()
        ctx.search.return_value = [video]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "rename_title"),
            patch.object(cli, "remove_writer"),
            patch.object(cli, "add_writer", return_value=True),
        ):
            assert cli.rename_writer(_args(old="TBD", new="Bob", dry_run=True)) == 0

        video.reload.assert_not_called()

    def test_rename_writer_does_not_count_a_skipped_video(self) -> None:
        video = _video("Alice, TBD - Example", writers=["Alice", "TBD"])
        ctx = MagicMock()
        ctx.search.return_value = [video]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "rename_title"),
            patch.object(cli, "remove_writer"),
            patch.object(cli, "add_writer", return_value=False),
        ):
            assert cli.rename_writer(_args(old="TBD", new="Unknown")) == 0


class TestListHandlers:
    @pytest.mark.parametrize("source", ["search", "collection", "studio", "writer", "no_studio", "all"])
    def test_list_videos_selects_the_requested_source(self, source: str, capsys: pytest.CaptureFixture[str]) -> None:
        video = _video("Writer A - Example")
        ctx = MagicMock()
        ctx.search.return_value = [video]
        ctx.collection.return_value.items.return_value = [video]
        ctx.all_videos.return_value = [video]
        values: dict[str, object] = {
            "search_title": None,
            "collection": None,
            "studio": None,
            "writer": None,
            "no_studio": False,
            "reload": True,
            "title": None,
            "startswith": None,
            "regex": None,
            "no_title_spaces": False,
        }
        if source == "search":
            values["search_title"] = "Example"
        elif source == "collection":
            values["collection"] = "Target"
        elif source == "studio":
            values["studio"] = "Example Studio"
        elif source == "writer":
            values["writer"] = "Writer A"
        elif source == "no_studio":
            values["no_studio"] = True

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.list_videos(_args(**values)) == 0

        assert "Title: Writer A - Example" in capsys.readouterr().out
        if source == "search":
            ctx.search.assert_called_once_with(filters={"title": "Example"}, reload=True)
        elif source == "collection":
            ctx.collection.assert_called_once_with("Target")
        elif source == "studio":
            ctx.search.assert_called_once_with(studio__exact="Example Studio", sort="titleSort", reload=True)
        elif source == "writer":
            ctx.search.assert_called_once_with(filters={"writer": "Writer A"}, reload=True)
        elif source == "no_studio":
            ctx.search.assert_called_once_with(studio__exact="", sort="titleSort", reload=False)
        else:
            ctx.all_videos.assert_called_once_with(reload=True)

    def test_list_videos_composes_client_side_title_filters(self, capsys: pytest.CaptureFixture[str]) -> None:
        accepted = _video("Writer A - Target Example")
        wrong_title = _video("Writer A - Other")
        wrong_prefix = _video("Writer B - Target Example")
        wrong_regex = _video("Writer A - Target Different")
        ctx = MagicMock()
        ctx.all_videos.return_value = [accepted, wrong_title, wrong_prefix, wrong_regex]
        args = _args(
            search_title=None,
            collection=None,
            studio=None,
            writer=None,
            no_studio=False,
            reload=False,
            title="target",
            startswith="writer a",
            regex="example$",
            no_title_spaces=False,
        )

        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.list_videos(args) == 0

        assert capsys.readouterr().out == "Title: Writer A - Target Example\n"

    def test_list_collections_filters_and_tolerates_item_errors(self, capsys: pytest.CaptureFixture[str]) -> None:
        good = MagicMock(title="Keep Good")
        good.items.return_value = [1, 2]
        broken = MagicMock(title="Keep Broken")
        broken.items.side_effect = RuntimeError("unavailable")
        skipped = MagicMock(title="Other")
        ctx = MagicMock()
        ctx.section.collections.return_value = [good, broken, skipped]

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.list_collections(_args(pattern="keep")) == 0

        output = capsys.readouterr().out
        assert "   2: Keep Good" in output
        assert "   0: Keep Broken" in output
        assert "Other" not in output

    def test_list_collections_can_omit_video_counts(self, capsys: pytest.CaptureFixture[str]) -> None:
        matching = MagicMock(title="Keep Collection")
        skipped = MagicMock(title="Other Collection")
        ctx = MagicMock()
        ctx.section.collections.return_value = [matching, skipped]

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.list_collections(_args(pattern="keep", no_count=True)) == 0

        assert capsys.readouterr().out == "Keep Collection\n"
        matching.items.assert_not_called()
        skipped.items.assert_not_called()

    def test_list_collections_no_count_flag_is_parsed_with_pattern(self) -> None:
        args = cli.build_parser().parse_args(["list", "collections", "keep", "--no-count"])

        assert args.func is cli.list_collections
        assert args.pattern == "keep"
        assert args.no_count is True

    def test_list_studios_counts_and_filters(self, capsys: pytest.CaptureFixture[str]) -> None:
        ctx = MagicMock()
        ctx.all_videos.return_value = [
            _video("One", studio="Example Studio"),
            _video("Two", studio="Example Studio"),
            _video("Three", studio="Other Studio"),
            _video("Four"),
        ]

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.list_studios(_args(pattern="example")) == 0

        output = capsys.readouterr().out
        assert "   2: Example Studio" in output
        assert "Other Studio" not in output

    def test_writer_lists_count_repeated_values(self, capsys: pytest.CaptureFixture[str]) -> None:
        first = _video("One", writers=["Writer A", "Writer B"])
        second = _video("Two", writers=["Writer A"])
        ctx = MagicMock()
        ctx.collection.return_value.items.return_value = [first, second]
        ctx.search.return_value = [first, second]

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.list_writers(_args(collection="Target")) == 0
            assert cli.list_studio_writers(_args(studio="Example Studio")) == 0

        output = capsys.readouterr().out
        assert output.count("   2: Writer A") == 2
        ctx.search.assert_called_once_with(studio__exact="Example Studio", sort="titleSort", reload=True)

    @pytest.mark.parametrize(
        ("kind", "video"),
        [
            ("uncategorized", _video("Uncategorized")),
            ("no-hair", _video("No Hair")),
            ("uncollected", _video("Uncollected")),
            ("merged", _video("Merged", guids=["one", "two"])),
            ("potential-indie", _video("Writer A - Example")),
            ("multi-f-without-category", _video("Writer A, Writer B - Example")),
        ],
    )
    def test_list_special_kinds_report_matching_videos(
        self, kind: str, video: SimpleNamespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ctx = MagicMock()
        ctx.search.return_value = [video]
        ctx.all_videos.return_value = [video]
        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "collection_titles", return_value=set()),
            patch.object(cli, "writers_from_title", return_value=["Writer A", "Writer B"]),
        ):
            assert cli.list_special(_args(kind=kind, base_dir="/media")) == 0

        assert f"Title: {video.title}" in capsys.readouterr().out

    def test_no_composition_excludes_the_current_composition_collections(self) -> None:
        ctx = MagicMock()
        ctx.search.return_value = []
        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.list_special(_args(kind="no-composition", base_dir="/media")) == 0

        excluded = {part["collection!"] for part in ctx.search.call_args.kwargs["filters"]["and"]}
        assert {"01: Composition: Solo", "01: Composition: Female Only", "01: Composition: TTF"} <= excluded
        assert "01: Category: Non-Sexual" in excluded
        assert "01: Activity: Lesbian" not in excluded

    def test_multi_f_without_category_skips_videos_with_a_composition(self, capsys: pytest.CaptureFixture[str]) -> None:
        tagged = _video("Writer A, Writer B - Tagged", collections=["01: Composition: FF Only"])
        untagged = _video("Writer A, Writer B - Untagged", collections=["01: Activity: Lesbian"])
        ctx = MagicMock()
        ctx.all_videos.return_value = [tagged, untagged]
        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.list_special(_args(kind="multi-f-without-category", base_dir="/media")) == 0

        output = capsys.readouterr().out
        assert untagged.title in output
        assert tagged.title not in output

    def test_list_special_rejects_an_unknown_kind(self) -> None:
        with patch.object(cli, "build_context"), pytest.raises(ValueError, match="Unsupported special list kind"):
            cli.list_special(_args(kind="unknown", base_dir="/media"))


class TestSmartCollectionsAndInventory:
    def test_generated_studio_filters_ignore_invalid_collections(self, capsys: pytest.CaptureFixture[str]) -> None:
        unrelated = MagicMock(title="Manual")
        nonsmart = MagicMock(title="02: Studio: Manual", smart=False)
        broken = MagicMock(title="02: Studio: Broken", smart=True)
        broken.filters.side_effect = RuntimeError("bad filter")
        compound = MagicMock(title="02: Studio: Compound", smart=True)
        compound.filters.return_value = {"filters": {"and": [{"studio": "Compound"}]}}
        valid = MagicMock(title="02: Studio: Example", smart=True)
        valid.filters.return_value = {"filters": {"studio": "Example Studio"}}

        with patch.object(cli, "reload_if_partial"):
            assert cli._generated_studio_filter_values([unrelated, nonsmart, broken, compound, valid]) == {
                "example studio": {"Example Studio"}
            }

        assert "Unable to read smart collection filters" in capsys.readouterr().out

    def test_conflicting_generated_studio_filters_without_a_majority_are_unresolved(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        videos = [_video("One", studio="EXAMPLE"), _video("Two", studio="Example")]
        upper = MagicMock(title="02: Studio: EXAMPLE", smart=True)
        upper.filters.return_value = {"filters": {"studio": "EXAMPLE"}}
        mixed = MagicMock(title="02: Studio: Example", smart=True)
        mixed.filters.return_value = {"filters": {"studio": "Example"}}

        with patch.object(cli, "reload_if_partial"):
            canonical, unresolved = cli._canonical_studio_spellings(videos, [upper, mixed])

        assert canonical == {}
        assert unresolved == {"example"}
        assert "no unique library majority" in capsys.readouterr().out

    def test_sync_smart_collections_creates_writer_collection(self) -> None:
        video = _video("Writer A - Example", writers=["Writer A"])
        ctx = MagicMock()
        ctx.all_videos.return_value = [video]
        ctx.section.collections.return_value = []

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "create_smart_collection") as create,
        ):
            assert cli.sync_smart_collections(_args()) == 0

        create.assert_called_once_with(
            ctx.section,
            title="03: Star: Writer A",
            sort="titleSort:asc",
            filters={"writer": "Writer A"},
            dry_run=False,
        )

    def test_require_inventory_config_rejects_missing_section(self) -> None:
        with (
            patch.object(cli, "load_inventory_config", return_value=None),
            pytest.raises(ValueError, match=r"No \[inventory\] section configured"),
        ):
            cli._require_inventory_config(_args(config="plex.yaml"))

    def test_require_inventory_config_returns_configured_section(self) -> None:
        config = SimpleNamespace(index="inventory")
        with patch.object(cli, "load_inventory_config", return_value=config):
            assert cli._require_inventory_config(_args(config="plex.yaml")) is config

    def test_inventory_diff_reports_attributed_and_unattributed_changes(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = SimpleNamespace(index="inventory")
        audit_config = SimpleNamespace(sink="opensearch", opensearch=SimpleNamespace(index="audit-index"))
        changes = [
            SimpleNamespace(title="B", added=["New"], removed=[], attributed=True),
            SimpleNamespace(title="A", added=[], removed=["Old"], attributed=False),
        ]
        args = _args(run_a="run-1", run_b="run-2", no_attribution=False)

        with (
            patch.object(cli, "_require_inventory_config", return_value=config),
            patch.object(cli, "load_logging_config", return_value=audit_config),
            patch("plexadm.inventory.diff_snapshots", return_value=("run-1", "run-2", changes)) as diff,
        ):
            assert cli.inventory_diff(args) == 0

        diff.assert_called_once_with(config, run_a="run-1", run_b="run-2", audit_index="audit-index")
        output = capsys.readouterr().out
        assert "'A' lost: Old [UNATTRIBUTED" in output
        assert "'B' gained: New" in output
        assert "2 videos changed, 1 with at least one unattributed change" in output

    def test_inventory_diff_without_changes_skips_audit_lookup(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = SimpleNamespace(index="inventory")
        args = _args(run_a=None, run_b=None, no_attribution=True)

        with (
            patch.object(cli, "_require_inventory_config", return_value=config),
            patch.object(cli, "load_logging_config") as load_logging,
            patch("plexadm.inventory.diff_snapshots", return_value=("first", "second", [])) as diff,
        ):
            assert cli.inventory_diff(args) == 0

        load_logging.assert_not_called()
        diff.assert_called_once_with(config, run_a=None, run_b=None, audit_index=None)
        assert "No collection membership changes" in capsys.readouterr().out


class TestCollectionMaintenance:
    def test_retarget_writer_ppv_updates_only_simple_matching_smart_collection(self) -> None:
        old = MagicMock(title="Old PPV", smart=False)
        new = MagicMock(title="New PPV", smart=False)
        item = _video("Writer A - Example")
        old.items.return_value = [item]
        simple = MagicMock(title="Writer A Picks", smart=True)
        simple.filters.return_value = {"sort": "titleSort:asc", "filters": {"collection": "old-key"}}
        compound = MagicMock(title="Writer A Compound", smart=True)
        compound.filters.return_value = {"filters": {"collection": "old-key", "writer": "Writer A"}}
        no_reference = MagicMock(title="Writer A Other", smart=True)
        no_reference.filters.return_value = {"filters": {"collection": "different-key"}}
        unrelated = MagicMock(title="Other Picks", smart=True)
        ctx = MagicMock()
        ctx.collection.side_effect = lambda title: old if title == "Old PPV" else new
        ctx.section.collections.return_value = [simple, compound, no_reference, unrelated]
        args = _args(
            old_collection="Old PPV",
            new_collection="New PPV",
            name_contains="Writer A",
            writer="Writer A",
        )

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "collection_filter_key", return_value="old-key"),
            patch.object(cli, "has_collection", return_value=False),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "add_items", return_value=1),
            patch.object(cli, "remove_items", return_value=1),
            patch.object(cli, "update_smart_collection_filters") as update,
        ):
            assert cli.retarget_writer_ppv(args) == 0

        update.assert_called_once_with(
            simple,
            section=ctx.section,
            sort="titleSort:asc",
            filters={"and": [{"collection": "New PPV"}, {"writer": "Writer A"}]},
            dry_run=False,
        )

    def test_rename_collections_applies_regex_only_to_changed_titles(self) -> None:
        changed = MagicMock(title="Old Prefix: Example")
        unchanged = MagicMock(title="Other")
        ctx = MagicMock()
        ctx.section.collections.return_value = [changed, unchanged]

        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "reload_if_partial"),
            patch.object(cli, "rename_collection") as rename,
        ):
            assert cli.rename_collections(_args(pattern="^Old Prefix", replacement="New Prefix")) == 0

        rename.assert_called_once_with(changed, "New Prefix: Example", dry_run=False)


class TestToolsAndTop:
    @pytest.mark.parametrize(
        "title, location",
        [
            ("Writer A - Message 1", "/media/different - Message 1.mp4"),
            ("Writer A - Question?", "/media/different.mp4"),
            ("Writer A - Café", "/media/different.mp4"),
        ],
    )
    def test_rename_candidates_ignore_intentionally_nonstandard_filenames(self, title: str, location: str) -> None:
        ctx = MagicMock()
        ctx.all_videos.return_value = [_video(title, locations=[location])]
        assert list(cli._rename_candidates(ctx, None)) == []

    def test_find_missing_file_reports_matches_and_failure(self, capsys: pytest.CaptureFixture[str]) -> None:
        ctx = MagicMock()
        ctx.all_videos.return_value = [_video("Found", locations=["/media/found.mp4"])]

        with patch.object(cli, "build_context", return_value=ctx):
            assert cli.find_missing_file(_args(path="/media/found.mp4")) == 0
            assert cli.find_missing_file(_args(path="/media/missing.mp4")) == 1

        output = capsys.readouterr().out
        assert "Title: Found" in output
        assert "No Plex item found for /media/missing.mp4" in output

    def test_filename_mapping_output(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        mapping = tmp_path / "map.json"
        mapping.write_text('{"b": "two", "a": "one"}', encoding="utf-8")

        assert cli.gen_ofdl_names(_args(map_file=str(mapping))) == 0

        output = capsys.readouterr().out.splitlines()
        assert output == ["a: one", "b: two"]

    @pytest.mark.parametrize(
        ("filename", "prefix", "expected"),
        [
            (
                "Scene 8 From Dinner Party The - 1080p.mp4",
                "Writer A",
                "Writer A - The Dinner Party (Scene #8).mp4",
            ),
            (
                "Scene 1 From Example Vol4 - 720p.mp4",
                None,
                "TBD - Example #4 (Scene #1).mp4",
            ),
            (
                "Scene 2 From Example Volume 3 - Low.mp4",
                None,
                "TBD - Example #3 (Scene #2).mp4",
            ),
        ],
    )
    def test_dlscenes_name(self, filename: str, prefix: str | None, expected: str) -> None:
        assert cli.dlscenes_name(filename, prefix=prefix) == expected

    def test_wowgirls_name(self) -> None:
        assert (
            cli.wowgirls_name("BlackAngel_SecondWriter_BreakfastByThePool_1920x1080_30fps.mp4")
            == "Black Angel aka Kate Rose, Second Writer - Breakfast By The Pool.mp4"
        )

    def test_ultralove_name(self) -> None:
        assert (
            cli.ultralove_name("captivating-approach_kate-rose_second-writer_3840x2160.mp4")
            == "Black Angel aka Kate Rose, Second Writer - Captivating Approach.mp4"
        )

    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            ("Scene 8 From Example - 1080p.mp4", "dlscenes"),
            ("WriterOne_ExampleTitle_1920x1080_30fps.mp4", "wowgirls"),
            ("example-title_writer-one_1920x1080.mp4", "ultralove"),
            ("Writer One - Example Title.mp4", None),
        ],
    )
    def test_detect_naming_scheme(self, filename: str, expected: str | None) -> None:
        assert cli.detect_naming_scheme(filename) == expected

    @pytest.mark.parametrize(
        ("handler", "filename", "expected_name"),
        [
            (
                cli.fix_dlscenes_name,
                "Scene 2 From Example V3 - 1080p.mp4",
                "Writer A - Example #3 (Scene #2).mp4",
            ),
            (
                cli.fix_wowgirls_name,
                "WriterOne_ExampleTitle_1920x1080_30fps.mp4",
                "Writer One - Example Title.mp4",
            ),
            (
                cli.fix_ultralove_name,
                "example-title_writer-one_1920x1080.mp4",
                "Writer One - Example Title.mp4",
            ),
        ],
    )
    def test_fixnames_handlers_move_file(
        self,
        tmp_path: Path,
        handler: Callable[[argparse.Namespace], int],
        filename: str,
        expected_name: str,
    ) -> None:
        source = tmp_path / filename
        source.touch()
        args = _args(filename=str(source), prefix="Writer A")

        with patch.object(cli.shutil, "move") as move:
            assert handler(args) == 0

        move.assert_called_once_with(str(source), str(tmp_path / expected_name))

    def test_fixnames_auto_routes_and_noops_target_format(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = tmp_path / "WriterOne_ExampleTitle_1920x1080_30fps.mp4"
        source.touch()
        with patch.object(cli.shutil, "move") as move:
            assert cli.fix_name_auto(_args(filename=str(source), prefix=None)) == 0
        move.assert_called_once_with(str(source), str(tmp_path / "Writer One - Example Title.mp4"))

        target = tmp_path / "Writer One - Example Title.mp4"
        target.touch()
        assert cli.fix_name_auto(_args(filename=str(target), prefix=None)) == 0
        assert "already looks like it's in the target format" in capsys.readouterr().out

    def test_fixnames_auto_rejects_unknown_name(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        source = tmp_path / "unknown.mp4"
        source.touch()
        assert cli.fix_name_auto(_args(filename=str(source), prefix=None)) == 1
        assert "Could not detect dlscenes, wowgirls, or ultralove" in capsys.readouterr().out

    def test_fixnames_missing_file_is_reported(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        source = tmp_path / "WriterOne_ExampleTitle_1920x1080_30fps.mp4"
        assert cli.fix_wowgirls_name(_args(filename=str(source))) == 1
        assert f"File '{source}' does not exist" in capsys.readouterr().out

    def test_fixnames_refuses_to_overwrite_existing_target(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = tmp_path / "WriterOne_ExampleTitle_1920x1080_30fps.mp4"
        target = tmp_path / "Writer One - Example Title.mp4"
        source.touch()
        target.touch()

        with patch.object(cli.shutil, "move") as move:
            assert cli.fix_wowgirls_name(_args(filename=str(source))) == 1

        move.assert_not_called()
        assert f"Refusing to overwrite existing file '{target}'" in capsys.readouterr().out

    def test_ofdl_rsync_returns_subprocess_status(self, capsys: pytest.CaptureFixture[str]) -> None:
        with patch.object(cli.subprocess, "call", return_value=23) as subprocess_call:
            assert cli.ofdl_rsync(_args(source="source/", destination="host:dest/")) == 23

        subprocess_call.assert_called_once_with(["rsync", "-avh", "--progress", "source/", "host:dest/"])
        assert "rsync -avh --progress source/ host:dest/" in capsys.readouterr().out

    def test_remove_fps_title_moves_to_clean_name(self) -> None:
        with patch.object(cli.shutil, "move") as move:
            assert cli.remove_fps_title(_args(filename="/media/example_24fps.mp4")) == 0

        move.assert_called_once_with("/media/example_24fps.mp4", "/media/example.mp4")

    def test_upload_vids_uses_temporary_remote_name_then_unlinks(self, tmp_path: Path) -> None:
        first = tmp_path / "Writer A - First.mp4"
        second = tmp_path / "Writer B, Writer C - Second.mp4"
        first.touch()
        second.touch()

        with (
            patch.object(cli.Path, "cwd", return_value=tmp_path),
            patch.object(cli.subprocess, "run") as run,
            patch.object(cli.Path, "unlink") as unlink,
        ):
            assert cli.upload_vids(_args(upload_path="/uploads", remote_host="media-host")) == 0

        expected_calls = [
            call(["ssh", "media-host", "mkdir", "/uploads/Writer A"], check=False),
            call(
                ["scp", str(first), "media-host:/uploads/Writer A/Writer A - First.mp4.tmp"],
                check=True,
            ),
            call(
                [
                    "ssh",
                    "media-host",
                    "mv",
                    "/uploads/Writer A/Writer A - First.mp4.tmp",
                    "/uploads/Writer A/Writer A - First.mp4",
                ],
                check=True,
            ),
            call(["ssh", "media-host", "mkdir", "/uploads/Writer B"], check=False),
            call(
                ["scp", str(second), "media-host:/uploads/Writer B/Writer B, Writer C - Second.mp4.tmp"],
                check=True,
            ),
            call(
                [
                    "ssh",
                    "media-host",
                    "mv",
                    "/uploads/Writer B/Writer B, Writer C - Second.mp4.tmp",
                    "/uploads/Writer B/Writer B, Writer C - Second.mp4",
                ],
                check=True,
            ),
        ]
        assert run.call_count == len(expected_calls)
        run.assert_has_calls(expected_calls, any_order=True)
        assert unlink.call_count == 2

    @pytest.mark.parametrize("source", ["categories", "studios", "writers-without-studios"])
    def test_print_top_sources(self, source: str, capsys: pytest.CaptureFixture[str]) -> None:
        ctx = MagicMock()
        collection = MagicMock(title="01: Activity: Example")
        collection.items.return_value = [1, 2]
        ctx.section.collections.return_value = [collection, MagicMock(title="Unrelated")]
        ctx.all_videos.return_value = [
            _video("Writer A - One", studio="Example Studio"),
            _video("Writer A - Two", studio="Example Studio"),
            _video("Writer B - Three", studio="Other Studio"),
        ]
        ctx.search.return_value = [_video("Writer A - One"), _video("Writer A - Two")]
        args = _args(source=source, limit=5, collection=None, scenes=False)

        with patch.object(cli, "build_context", return_value=ctx), patch.object(cli, "reload_if_partial"):
            assert cli.print_top(args) == 0

        output = capsys.readouterr().out
        if source == "categories":
            assert "   2: 01: Activity: Example" in output
        elif source == "studios":
            assert "   2: Example Studio" in output
        else:
            assert "   2: Writer A" in output

    def test_print_top_scene_filter_excludes_non_scene_titles(self, capsys: pytest.CaptureFixture[str]) -> None:
        ctx = MagicMock()
        ctx.search.return_value = [
            _video("Writer A - Feature (Scene #1)"),
            _video("Writer B - Standalone"),
        ]

        with patch.object(cli, "build_context", return_value=ctx):
            assert (
                cli.print_top(
                    _args(
                        source="scenes-without-studios",
                        limit=5,
                        collection=None,
                        scenes=True,
                    )
                )
                == 0
            )

        output = capsys.readouterr().out
        assert "Writer A" in output
        assert "Writer B" not in output


class TestArgumentDispatch:
    @pytest.mark.parametrize(
        ("argv", "handler", "attribute", "value"),
        [
            (["list", "videos", "--writer", "Writer A"], cli.list_videos, "writer", "Writer A"),
            (["collection", "add-title", "Target", "needle"], cli.add_matching_titles, "pattern", "needle"),
            (["collection", "add-solo", "writers.txt"], cli.add_solo, "file", "writers.txt"),
            (["studio", "rename", "Old", "New"], cli.rename_studio, "new", "New"),
            (["writers", "set-from-titles"], cli.set_writers_from_titles, "writers_command", "set-from-titles"),
            (["writers", "rename", "Unknown", "TBD"], cli.rename_writer, "new", "TBD"),
            (["smart-collections", "sync"], cli.sync_smart_collections, "smart_command", "sync"),
            (["fixnames", "dlscenes", "clip.mp4"], cli.fix_dlscenes_name, "filename", "clip.mp4"),
            (["fixnames", "wowgirls", "clip.mp4"], cli.fix_wowgirls_name, "filename", "clip.mp4"),
            (["fixnames", "ultralove", "clip.mp4"], cli.fix_ultralove_name, "filename", "clip.mp4"),
            (["fixnames", "auto", "clip.mp4"], cli.fix_name_auto, "filename", "clip.mp4"),
            (["top", "studios", "--limit", "3"], cli.print_top, "limit", 3),
            (["stash", "reconcile", "--limit", "2"], cli.stash_reconcile, "limit", 2),
            (
                ["stash", "reconcile", "--added-in-last-days", "7"],
                cli.stash_reconcile,
                "added_in_last_days",
                7,
            ),
            (["inventory", "diff", "--run-a", "one"], cli.inventory_diff, "run_a", "one"),
        ],
    )
    def test_parser_routes_command_families(
        self, argv: list[str], handler: object, attribute: str, value: object
    ) -> None:
        args = cli.build_parser().parse_args(argv)
        assert args.func is handler
        assert getattr(args, attribute) == value

    def test_main_marks_scene_top_sources_and_returns_audit_failure(self, capsys: pytest.CaptureFixture[str]) -> None:
        seen: list[argparse.Namespace] = []

        def handler(args: argparse.Namespace) -> int:
            seen.append(args)
            return 0

        parser = MagicMock()
        parser.parse_args.return_value = _args(
            func=handler,
            command="top",
            source="unrated-scenes",
            scenes=False,
        )
        with (
            patch.object(cli, "build_parser", return_value=parser),
            patch.object(cli, "load_logging_config", return_value=SimpleNamespace()),
            patch.object(cli.audit, "configure"),
            patch.object(cli.audit, "set_invocation_context"),
            patch.object(cli.audit, "log_event"),
            patch.object(cli.audit, "has_failures", return_value=True),
        ):
            assert cli.main([]) == 1

        assert seen[0].scenes is True
        assert "audit log writes failed" in capsys.readouterr().out


class TestAddExclusiveWriters:
    TARGET = "01: Theme: Redhead Exclusive"

    def _run(
        self,
        tmp_path: Path,
        collections: list[SimpleNamespace],
        videos: list[SimpleNamespace],
        names: str,
        *,
        hair_color: str | None = None,
    ) -> tuple[int, MagicMock, MagicMock, MagicMock, MagicMock]:
        writer_file = tmp_path / "writers.txt"
        writer_file.write_text(names, encoding="utf-8")
        ctx = MagicMock()
        ctx.section.collections.return_value = collections
        ctx.search.return_value = videos
        with (
            patch.object(cli, "build_context", return_value=ctx),
            patch.object(cli, "add_items", return_value=1) as add_items,
            patch.object(cli, "create_collection", return_value=1) as create_collection,
            patch.object(cli, "remove_items") as remove_items,
        ):
            code = cli.add_exclusive_writers(
                _args(collection=self.TARGET, file=str(writer_file), hair_color=hair_color)
            )
        return code, ctx, add_items, create_collection, remove_items

    def test_adds_only_videos_whose_several_writers_are_all_listed(self, tmp_path: Path) -> None:
        target = SimpleNamespace(title=self.TARGET, smart=False)
        both = _video("Both", writers=["ONE", "Two"])
        others = [
            _video("Alone", writers=["One"]),
            _video("Mixed", writers=["One", "Unlisted"]),
            _video("Placeholder", writers=["One", "TBD"]),
        ]

        code, ctx, add_items, create_collection, remove_items = self._run(
            tmp_path, [target], [both, *others], "One\nTwo\nTBD\n"
        )

        assert code == 0
        add_items.assert_called_once_with(target, [both], dry_run=False)
        create_collection.assert_not_called()
        remove_items.assert_not_called()
        filters = ctx.search.call_args.kwargs["filters"]["and"]
        assert {"collection!": cli.LOCKED_COLLECTION} in filters
        assert {"collection!": self.TARGET} in filters

    def test_hair_color_skips_videos_tagged_with_any_other_hair_color(self, tmp_path: Path) -> None:
        target = SimpleNamespace(title=self.TARGET, smart=False)
        writers = ["One", "Two"]
        red = _video("Red", writers=writers, collections=["01: Hair: Red"])
        untagged = _video("Untagged", writers=writers)
        blonde = _video("Blonde", writers=writers, collections=["01: Hair: Red", "01: Hair: Blonde"])
        unknown = _video("Unknown", writers=writers, collections=["01: Hair: Unknown"])

        code, _, add_items, _, remove_items = self._run(
            tmp_path, [target], [red, untagged, blonde, unknown], "One\nTwo\n", hair_color="Red"
        )

        assert code == 0
        add_items.assert_called_once_with(target, [red, untagged], dry_run=False)
        remove_items.assert_not_called()

    def test_creates_the_collection_when_it_does_not_exist(self, tmp_path: Path) -> None:
        both = _video("Both", writers=["One", "Two"])

        code, ctx, add_items, create_collection, _ = self._run(tmp_path, [], [both], "One\nTwo\n")

        assert code == 0
        create_collection.assert_called_once_with(ctx.section, title=self.TARGET, items=[both], dry_run=False)
        add_items.assert_not_called()
        assert {"collection!": self.TARGET} not in ctx.search.call_args.kwargs["filters"]["and"]

    def test_refuses_a_smart_collection(self, tmp_path: Path) -> None:
        smart = SimpleNamespace(title=self.TARGET, smart=True)

        code, ctx, add_items, create_collection, _ = self._run(tmp_path, [smart], [], "One\n")

        assert code == 1
        ctx.search.assert_not_called()
        add_items.assert_not_called()
        create_collection.assert_not_called()

    def test_an_empty_writer_file_searches_nothing(self, tmp_path: Path) -> None:
        code, ctx, add_items, create_collection, _ = self._run(tmp_path, [], [], "\n")

        assert code == 0
        ctx.search.assert_not_called()
        add_items.assert_not_called()
        create_collection.assert_not_called()
