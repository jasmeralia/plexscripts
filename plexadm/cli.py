from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import argcomplete

from plexadm import __version__, audit
from plexadm.comp_review import (
    ALL_CONFLICTS_COLLECTION,
    COMPOSITION_PREFIX,
    COMPOSITIONS,
    FFF_ORGY_REVIEW_COLLECTION,
    LESBIAN_COLLECTION,
    MULTI_WRITER_COLLECTION,
    SINGLE_WRITER_COLLECTION,
    composition_collection,
    conflict_pairs,
    conflicting_collections,
)
from plexadm.completion import (
    complete_collections,
    complete_studios,
    complete_writers,
    write_completion_cache,
)
from plexadm.config import (
    load_comp_conflict_guard,
    load_inventory_config,
    load_logging_config,
    resolve_bool_setting,
)
from plexadm.console import fail, info, ok, warn
from plexadm.dupes_report import DEFAULT_DUPES_BASE_DIR, _translate_path
from plexadm.dupes_report import dupes_report as tools_dupes_report
from plexadm.filters import (
    and_filter,
    in_collection,
    not_in_collection,
    or_filter,
    rated,
    title_contains,
    unrated,
    writer_any,
)
from plexadm.plex import (
    LOCKED_COLLECTION,
    NO_STUDIO_COLLECTION,
    UNRATED_COLLECTION,
    PlexContext,
    add_items,
    add_writer,
    collection_filter_key,
    collection_titles,
    create_collection,
    create_smart_collection,
    delete_collection,
    has_collection,
    lock_title_and_sort_title,
    mark_watched,
    reload_if_partial,
    remove_items,
    remove_writer,
    rename_collection,
    rename_title,
    scan_library,
    set_studio,
    sort_collection_by_title,
    update_smart_collection_filters,
)
from plexadm.progress import progress_prefix
from plexadm.stash_reconcile import reconcile as stash_reconcile
from plexadm.stash_sync_tags import sync_tags as stash_sync_tags
from plexadm.writers import (
    HAIR_PREFIX,
    all_listed_co_writers,
    has_other_hair_color,
    missing_title_writers,
    read_writer_file,
    replace_writer_in_title,
    writers_from_title,
)

INDEPENDENT_STUDIO = "Independent Content"
MISC_REVIEW_PREFIX = "77: Misc Review: "
LESBIAN_SINGLE_WRITER_REVIEW_COLLECTION = f"{MISC_REVIEW_PREFIX}Lesbian Single-Writer"
CUMSHOT_ABSENT_REVIEW_COLLECTION = f"{MISC_REVIEW_PREFIX}Cumshot Absent"
NO_COMPOSITION_REVIEW_COLLECTION = f"{MISC_REVIEW_PREFIX}No Composition"
NO_HAIR_COLOR_REVIEW_COLLECTION = f"{MISC_REVIEW_PREFIX}No Hair Color"
NO_HAIR_COLOR_INDIE_COLLECTION = f"{NO_HAIR_COLOR_REVIEW_COLLECTION} (Indie)"
NON_SEXUAL_COLLECTION = "01: Category: Non-Sexual"
HAIR_COLOR_PREFIX = HAIR_PREFIX
PPV_COLLECTION = "01: Category: PPV"
PPV_FILENAME_PATTERN = "*- PPV *"
SOLO_COLLECTION = composition_collection("Solo")
DEFAULT_CATALOG_NAME = "library_export.json"
CHECKOUT_REFERENCE_DIR = Path(__file__).resolve().parents[1] / "reference"
INSTALLED_REFERENCE_DIR = Path("/usr/local/share/plexadm/reference")
REQUIRED_WRITER_FILES = ("writers_trans_mtf.txt", "writers_redhead.txt")
OTHER_HAIR_FILES = (
    "writers_black_hair.txt",
    "writers_blonde.txt",
    "writers_blue_hair.txt",
    "writers_brunette.txt",
)
DEFAULT_SHORT_VIDEO_MAX_DURATION_MS = 90_000
# A Plex filter field matching on collections, with or without an operator ("collection!").
_COLLECTION_FILTER_FIELD = re.compile(r"(?:movie\.)?collection[!<>=&]*")

WOWGIRLS_ALIASES = {
    "Bella Spark": "Bella Spark aka Emma White",
    "Emma White": "Bella Spark aka Emma White",
    "Black Angel": "Black Angel aka Kate Rose",
    "Kate Rose": "Black Angel aka Kate Rose",
    "Catalina": "Catalina aka Crystal Gold",
    "Crystal Gold": "Catalina aka Crystal Gold",
    "Elin Flame": "Elin Flame aka Elin Holm",
    "Elin Holm": "Elin Flame aka Elin Holm",
    "Kamy": "Kamy aka Leona Mia",
    "Leona Mia": "Kamy aka Leona Mia",
    "Madison": "Karina Grand aka Madison",
    # The live source script intentionally uses "Grant" as the input spelling.
    "Karina Grant": "Karina Grand aka Madison",
    "Leona Levi": "Leona Levi aka Zoi",
    "Zoi": "Leona Levi aka Zoi",
    "Clany": "Marceline Moore aka Clany",
    "Marceline Moore": "Marceline Moore aka Clany",
    "Mia Ferrari": "Mia Ferrari aka Shelly Bliss",
    "Shelly Bliss": "Mia Ferrari aka Shelly Bliss",
    "Divina": "Sheri Vi aka Divina",
    "Sheri Vi": "Sheri Vi aka Divina",
    "Spooky Boo Boo": "SpookyBooBoo aka Deloris Jean",
    "Deloris Jean": "SpookyBooBoo aka Deloris Jean",
    "Nancy A": "Nancy Ace",
}

ULTRALOVE_ALIASES = {
    **WOWGIRLS_ALIASES,
    "SpookyBooBoo": "SpookyBooBoo aka Deloris Jean",
}
ULTRALOVE_ALIASES.pop("Spooky Boo Boo")

# The "01: Category:" taxonomy is being split into narrower prefixes (see
# `plexadm collection rename-categories` / stash_backfill_tags._EXISTING_CATEGORY_RENAMES).
# Anything that used to recognize a collection as "a category" by checking for a literal
# "01: Category:" substring needs to check this whole family instead, or it'll silently stop
# seeing most collections once they're renamed. Deliberately excludes "01: Hair:" - hair is a
# separate axis, not part of the category taxonomy, same as before the rename.
CATEGORY_TAXONOMY_PREFIXES = (
    "01: Category:",
    "01: Activity:",
    "01: Attributes:",
    "01: Composition:",
    "01: Cumshot:",
    "01: Prop:",
    "01: Theme:",
)

# Membership in any of these means a video's composition is already classified.
EXCLUDED_COMPOSITION_COLLECTIONS = [
    *(composition_collection(name) for name in COMPOSITIONS),
    "01: Category: Non-Sexual",
]

EXCLUDED_HAIR_COLLECTIONS = [
    "01: Hair: Black",
    "01: Hair: Blonde",
    "01: Hair: Blue",
    "01: Hair: Brunette",
    "01: Hair: Green",
    "01: Hair: Pink",
    "01: Hair: Purple",
    "01: Hair: Red",
    "01: Hair: Silver",
    "01: Hair: White",
    "01: Hair: Unknown",
]


def build_context(args: argparse.Namespace) -> PlexContext:
    return PlexContext.from_config(args.config)


def refresh_completion_cache(args: argparse.Namespace) -> int:
    path = write_completion_cache(build_context(args))
    print(ok(f"Completion cache refreshed: {path}"))
    return 0


def scan_library_command(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    if args.dry_run:
        print(info(f"Would scan Plex library section '{ctx.section.title}' (dry run)."))
        return 0
    print(info(f"Scanning Plex library section '{ctx.section.title}'..."))
    scan_library(ctx)
    print(ok("Plex library scan complete."))
    return 0


def print_title(video: Any) -> None:
    print(f"Title: {video.title}")


def is_scene(video: Any) -> bool:
    return " (Scene #" in video.title


def video_matches_text(video: Any, pattern: str, *, startswith: bool = False) -> bool:
    title = video.title.lower()
    needle = pattern.lower()
    return title.startswith(needle) if startswith else needle in title


def video_has_exact_writer(video: Any, name: str) -> bool:
    return any(str(writer).lower() == name.lower() for writer in getattr(video, "writers", []) or [])


def without_comp_conflicts(videos: list[Any], target: str, config_path: str | None) -> list[Any]:
    """Drop videos already holding something that contradicts `target`, if the guard is on.

    For rules that only guess at a composition (a studio, a word in the title, a Stash tag): what a
    video already has wins. Without this, a membership removed to resolve a comp review conflict is
    added straight back on the next run. Off by default - see `load_comp_conflict_guard`.
    """
    if not load_comp_conflict_guard(config_path):
        return videos
    conflicting = conflicting_collections(target)
    kept = []
    for video in videos:
        clashes = sorted(collection_titles(video) & conflicting)
        if clashes:
            print(warn(f"Not adding '{video.title}' to '{target}' - it conflicts with '{', '.join(clashes)}'"))
        else:
            kept.append(video)
    return kept


def _target_collection(ctx: PlexContext, name: str) -> Any:
    """Look up a collection whose members are about to change, which rules out a smart one."""
    return _require_regular(ctx.collection(name))


def _require_regular(collection: Any) -> Any:
    if getattr(collection, "smart", False):
        raise ValueError(f"'{collection.title}' is a smart collection: videos cannot be added to or removed from it.")
    return collection


def _collection_filter_values(node: Any) -> Iterator[str]:
    """Yield every collection named anywhere in a Plex filter tree."""
    if isinstance(node, list):
        for item in node:
            yield from _collection_filter_values(item)
    elif isinstance(node, dict):
        for field, value in node.items():
            if _COLLECTION_FILTER_FIELD.fullmatch(field):
                yield from (str(item) for item in (value if isinstance(value, list) else [value]))
            else:
                yield from _collection_filter_values(value)


def _reject_smart_collection_filters(section: Any, filters: dict[str, Any]) -> None:
    """Fail on a hand-written filter naming a smart collection, which would silently match nothing."""
    names = {name.lower(): name for name in _collection_filter_values(filters)}
    if not names:
        return
    for collection in section.collections():
        if collection.smart and str(collection.title).lower() in names:
            raise ValueError(
                f"Cannot filter on '{collection.title}': it is a smart collection, and Plex filters "
                "only match regular collections."
            )


def add_matching_titles(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    matches = []
    matched_count = 0
    for video in ctx.all_videos():
        if args.skip_scenes and is_scene(video):
            continue
        if video_matches_text(video, args.pattern, startswith=args.startswith):
            reload_if_partial(video, force=True)
            matched_count += 1
            if not has_collection(video, collection.title):
                print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
                matches.append(video)
            else:
                print(info(f"'{video.title}' is already part of '{collection.title}'"))
    added = add_items(collection, matches, dry_run=args.dry_run)
    print(info(f"{matched_count} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def add_search_results(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    patterns = args.pattern if isinstance(args.pattern, list) else [args.pattern]
    pattern_filters = [title_contains(pattern) for pattern in patterns]
    title_filter = pattern_filters[0] if len(pattern_filters) == 1 else or_filter(*pattern_filters)
    prefixes = tuple(args.exclude_collection_prefix or [])
    # A `collection!` filter cannot exclude a smart collection, and a video's tags never list one,
    # so the members of the excluded smart collections are dropped here instead. Looking each name
    # up also stops a misspelled one from silently excluding nothing.
    exclusions, smart_excluded = [], []
    for name in args.exclude_collection or []:
        excluded = ctx.collection(name)
        if getattr(excluded, "smart", False):
            smart_excluded.append(excluded)
        else:
            exclusions.append(not_in_collection(name))
    if prefixes:
        smart_excluded += [c for c in ctx.section.collections() if c.smart and str(c.title).startswith(prefixes)]
    smart_members = {video.ratingKey for excluded in smart_excluded for video in excluded.items()}
    filters = and_filter(not_in_collection(collection.title), title_filter, *exclusions)
    print(info(f"Search filters: {filters}"))
    results = ctx.search(filters=filters, reload=True)
    if smart_members:
        results = [video for video in results if video.ratingKey not in smart_members]
    if prefixes:
        # Plex's smart-filter DSL matches one specific collection at a time, not a text prefix -
        # there's no "collection! " filter that works across a whole family at once, so this has
        # to happen client-side against each video's already-reloaded collection list.
        results = [
            video for video in results if not any(title.startswith(prefixes) for title in collection_titles(video))
        ]
    results = without_comp_conflicts(results, str(collection.title), args.config)
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{collection.title}'"))
    added = add_items(collection, results, dry_run=args.dry_run)
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def add_writer_matches(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    matches = []
    matched_count = 0
    for video in ctx.all_videos():
        if args.pattern.lower() in video.title.lower():
            reload_if_partial(video, force=True)
            if video_has_exact_writer(video, args.pattern):
                matched_count += 1
                if not has_collection(video, collection.title):
                    print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
                    matches.append(video)
    added = add_items(collection, matches, dry_run=args.dry_run)
    print(info(f"{matched_count} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def add_writers_file(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    writers = read_writer_file(args.file)
    filters = and_filter(not_in_collection(collection.title), not_in_collection(LOCKED_COLLECTION), writer_any(writers))
    print(info(f"Search filters: {filters}"))
    results = ctx.search(filters=filters, reload=True)
    if args.single_writer_only:
        # Plex has no "writer count" smart filter, so a listed writer (e.g. a Solo performer)
        # who happens to co-star in a multi-writer scene would otherwise get that scene tagged
        # Solo too - filter it out here in Python instead.
        results = [video for video in results if len(getattr(video, "writers", None) or []) == 1]
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{collection.title}'"))
    added = add_items(collection, results, dry_run=args.dry_run)
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def add_exclusive_writers(args: argparse.Namespace) -> int:
    """Add videos whose several writers are all in the file. Never removes, so hand-picked ones stay."""
    ctx = build_context(args)
    writers = read_writer_file(args.file)
    if not writers:
        print(warn(f"No writers in {args.file}; nothing to add."))
        return 0
    collections = _collections_by_title(ctx.section)
    collection = collections.get(args.collection)
    if collection is not None and collection.smart:
        print(fail(f"Cannot add to '{args.collection}': it is a smart collection."))
        return 1
    clauses = [writer_any(writers), not_in_collection(LOCKED_COLLECTION)]
    if collection is not None:
        clauses.append(not_in_collection(args.collection))
    filters = and_filter(*clauses)
    print(info(f"Search filters: {filters}"))
    # Section listings cut writer lists short, so every result has to be reloaded before it is judged.
    results = [
        video
        for video in ctx.search(filters=filters, reload=True)
        if all_listed_co_writers((str(writer) for writer in video.writers), writers)
        and not (args.hair_color and has_other_hair_color(collection_titles(video), args.hair_color))
    ]
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{args.collection}'"))
    if collection is not None:
        added = add_items(collection, results, dry_run=args.dry_run)
    elif results:
        added = create_collection(ctx.section, title=args.collection, items=results, dry_run=args.dry_run)
    else:
        added = 0
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def add_solo(args: argparse.Namespace) -> int:
    """Add listed solo writers only when no other composition, or Lesbian, is already assigned."""
    ctx = build_context(args)
    collection = _target_collection(ctx, SOLO_COLLECTION)
    writers = read_writer_file(args.file)
    filters = and_filter(
        not_in_collection(SOLO_COLLECTION),
        not_in_collection(LOCKED_COLLECTION),
        writer_any(writers),
    )
    print(info(f"Search filters: {filters}"))
    results = ctx.search(filters=filters, reload=True)
    results = [
        video
        for video in results
        if len(getattr(video, "writers", None) or []) == 1
        and not any(
            title == LESBIAN_COLLECTION or (title.startswith(COMPOSITION_PREFIX) and title != SOLO_COLLECTION)
            for title in collection_titles(video)
        )
    ]
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{collection.title}'"))
    added = add_items(collection, results, dry_run=args.dry_run)
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def copy_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    source = ctx.collection(args.source)
    target = _target_collection(ctx, args.target)
    if getattr(source, "smart", False):
        # A `collection` filter only matches stored memberships, and a smart collection has none.
        present = {video.ratingKey for video in target.items()}
        results = [reload_if_partial(video) for video in source.items() if video.ratingKey not in present]
    else:
        filters = and_filter(in_collection(source.title), not_in_collection(target.title))
        results = ctx.search(filters=filters, reload=True)
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{target.title}'"))
    added = add_items(target, results, dry_run=args.dry_run)
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def copy_studio(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    target = _target_collection(ctx, args.collection)
    filters = and_filter({"studio": args.studio}, not_in_collection(target.title))
    results = without_comp_conflicts(ctx.search(filters=filters, reload=True), str(target.title), args.config)
    for index, video in enumerate(results, 1):
        print(warn(f"{progress_prefix(index, len(results))}'{video.title}' needs to be added to '{target.title}'"))
    added = add_items(target, results, dry_run=args.dry_run)
    print(info(f"{len(results)} matches found, {added} collections added.{dry_run_note(args)}"))
    return 0


def _headcount_compositions(writer_count: int) -> tuple[str, ...]:
    """Compositions for a scene of `writer_count` credited women and one uncredited man."""
    if writer_count == 2:
        return ("FFM",)
    if writer_count == 3:
        return ("FFFM", "Reverse Gangbang", "Orgy")
    return ("Reverse Gangbang", "Orgy")


def add_studio_headcount(args: argparse.Namespace) -> int:
    """Tag a studio whose writers are the women only, with one man in every scene. Add-only.

    Every such scene has at least two women and the studio's filenames name them all, so fewer than
    two writers is bad data: those videos get nothing, and the command fails once the rest are done.
    """
    ctx = build_context(args)
    pending: dict[str, list[Any]] = {name: [] for name in ("FFM", "FFFM", "Reverse Gangbang", "Orgy")}
    collections = {name: _target_collection(ctx, composition_collection(name)) for name in pending}
    videos = ctx.search(filters={"studio": args.studio}, reload=True)
    unidentified, undercredited = [], []
    for video in videos:
        writers = [str(writer).strip() for writer in getattr(video, "writers", None) or []]
        if len(writers) < 2:
            undercredited.append(f"'{video.title}' ({len(writers)} writer{'' if len(writers) == 1 else 's'})")
            continue
        if any(writer.lower() == "tbd" for writer in writers):
            unidentified.append(video)
        for name in _headcount_compositions(len(writers)):
            if not has_collection(video, collections[name].title):
                pending[name].append(video)
    for name, matches in pending.items():
        target = collections[name]
        for video in matches:
            print(warn(f"'{video.title}' needs to be added to '{target.title}'"))
        added = add_items(target, matches, dry_run=args.dry_run)
        print(info(f"{len(matches)} matches found, {added} added to '{target.title}'.{dry_run_note(args)}"))
    titles = f": {'; '.join(str(video.title) for video in unidentified)}" if unidentified else ""
    print(info(f"{len(unidentified)} with a TBD writer{titles}"))
    if undercredited:
        raise ValueError(
            f"{len(undercredited)} '{args.studio}' video(s) credit fewer than 2 writers and were not tagged - "
            f"fix their writers:\n  " + "\n  ".join(undercredited)
        )
    return 0


def remove_matching_titles(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    matches = []
    for video in ctx.all_videos():
        if video_matches_text(video, args.pattern):
            reload_if_partial(video, force=True)
            if has_collection(video, collection.title):
                print(warn(f"'{video.title}' needs to be removed from '{collection.title}'"))
                matches.append(video)
    removed = remove_items(collection, matches, dry_run=args.dry_run)
    print(info(f"{len(matches)} matches found, {removed} collections removed.{dry_run_note(args)}"))
    return 0


def add_duration_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    max_duration_ms = args.max_duration_ms
    min_duration_ms = args.min_duration_ms
    if max_duration_ms is None and min_duration_ms is None:
        # Neither bound given: preserve add-short's original behavior (short videos only).
        max_duration_ms = DEFAULT_SHORT_VIDEO_MAX_DURATION_MS
    extra_filters = json.loads(args.filters) if args.filters else {}
    _reject_smart_collection_filters(ctx.section, extra_filters)
    parts: list[dict[str, Any]] = []
    if max_duration_ms is not None:
        parts.append({"duration<<": max_duration_ms})
    if min_duration_ms is not None:
        parts.append({"duration>>": min_duration_ms})
    parts.extend({key: value} for key, value in extra_filters.items())
    parts.append(not_in_collection(collection.title))
    results = ctx.search(filters=and_filter(*parts), reload=True)
    for video in results:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    added = add_items(collection, results, dry_run=args.dry_run)
    print(info(f"{added} videos added to '{collection.title}'.{dry_run_note(args)}"))
    return 0


def add_orgy_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    results = ctx.search(filters=not_in_collection(collection.title), reload=True)
    matches = []
    for video in results:
        writers = getattr(video, "writers", None) or []
        if len(writers) >= args.min_writers:
            print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
            matches.append(video)
    added = add_items(collection, matches, dry_run=args.dry_run)
    print(info(f"{added} videos added to '{collection.title}'.{dry_run_note(args)}"))
    return 0


def add_vertical_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    results = ctx.search(filters=not_in_collection(collection.title), reload=True)
    matches = []
    for video in results:
        media = (getattr(video, "media", None) or [None])[0]
        width = getattr(media, "width", 0) or 0
        height = getattr(media, "height", 0) or 0
        if height > width:
            print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
            matches.append(video)
    added = add_items(collection, matches, dry_run=args.dry_run)
    print(info(f"{added} vertical videos added to '{collection.title}'.{dry_run_note(args)}"))
    return 0


def sync_unrated(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    to_add = ctx.search(filters=and_filter(unrated(), not_in_collection(collection.title)), reload=True)
    to_remove = ctx.search(filters=and_filter(rated(), {"collection=": collection.title}), reload=True)
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    for video in to_remove:
        print(warn(f"'{video.title}' needs to be removed from '{collection.title}'"))
    added = add_items(collection, to_add, dry_run=args.dry_run)
    removed = remove_items(collection, to_remove, dry_run=args.dry_run)
    print(info(f"{added} collections added.{dry_run_note(args)}"))
    print(info(f"{removed} collections removed.{dry_run_note(args)}"))
    return 0


def sync_no_studio(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    to_add = ctx.search(studio__exact="", sort="titleSort", reload=True)
    to_add = [video for video in to_add if not has_collection(video, collection.title)]
    # Plex's advanced dict-filter syntax ("studio!": "") silently returns zero results for this
    # field, regardless of how many videos actually have a studio set - confirmed live against
    # the real library (a kwarg-style studio__ne="" query correctly found real victims that the
    # dict form missed). Use the kwarg form instead; it can be combined with the dict-style
    # collection filter in the same search() call.
    to_remove = ctx.search(filters={"collection=": collection.title}, studio__ne="", reload=True)
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    for video in to_remove:
        print(warn(f"'{video.title}' needs to be removed from '{collection.title}'"))
    added = add_items(collection, to_add, dry_run=args.dry_run)
    removed = remove_items(collection, to_remove, dry_run=args.dry_run)
    print(info(f"{added} collections added.{dry_run_note(args)}"))
    print(info(f"{removed} collections removed.{dry_run_note(args)}"))
    return 0


def _matches_ppv_filename(video: Any) -> bool:
    """Plex has no native filter for filename/file path, only metadata fields - so unlike
    the other sync-* commands, this check has to happen in Python against each media part's
    filename rather than being expressible as a search filter."""
    locations = list(getattr(video, "locations", None) or [])
    return any(fnmatch.fnmatchcase(Path(location).name, PPV_FILENAME_PATTERN) for location in locations)


def add_ppv(args: argparse.Namespace) -> int:
    """Add-only: a filename that stops matching the PPV pattern (e.g. after a manual rename
    away from a platform's raw export name) does not mean the content stopped being valid PPV
    content - some legitimate PPV sources (e.g. MFC) just don't get exported with that naming
    convention. Removing on filename-mismatch alone was flagging real PPV videos for removal,
    so this only ever adds, never removes."""
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    to_add = ctx.search(filters=not_in_collection(collection.title), reload=True)
    to_add = [video for video in to_add if _matches_ppv_filename(video)]
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    added = add_items(collection, to_add, dry_run=args.dry_run)
    print(info(f"{added} collections added.{dry_run_note(args)}"))
    return 0


def lock_collection_titles(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = ctx.collection(args.collection)
    items = collection.items()
    for video in items:
        reload_if_partial(video, force=True)
    locked = 0
    for video in items:
        print(warn(f"'{video.title}' needs title/sort title locked"))
        if lock_title_and_sort_title(video, dry_run=args.dry_run):
            locked += 1
    print(info(f"{locked} of {len(items)} items had title/sort title locked.{dry_run_note(args)}"))
    return 0


def rename_categories(args: argparse.Namespace) -> int:
    # Local import: stash_backfill_tags imports EXCLUDED_COMPOSITION_COLLECTIONS/
    # EXCLUDED_HAIR_COLLECTIONS from this module, so a top-level import here would be circular.
    from plexadm.stash_backfill_tags import _EXISTING_CATEGORY_RENAMES, COMPOSITION_COLLECTIONS

    ctx = build_context(args)
    existing = {str(collection.title): collection for collection in ctx.section.collections()}
    renamed = 0
    skipped_composition = 0
    for old, new in sorted(_EXISTING_CATEGORY_RENAMES.items()):
        if old == new or old not in existing:
            continue
        if old in COMPOSITION_COLLECTIONS and not args.include_composition:
            skipped_composition += 1
            continue
        print(warn(f"'{old}' needs to be renamed to '{new}'"))
        rename_collection(existing[old], new, dry_run=args.dry_run)
        renamed += 1
    print(info(f"{renamed} collections renamed.{dry_run_note(args)}"))
    if skipped_composition:
        print(
            warn(
                f"{skipped_composition} composition collections skipped (Stash tags aren't renamed "
                "yet, so backfill-tags matching would break - pass --include-composition once "
                "that's handled)."
            )
        )
    return 0


def sync_lesbian_single_writer(args: argparse.Namespace) -> int:
    """Flag '01: Activity: Lesbian' members with exactly one credited writer - a lone
    credited performer is a strong signal the 'Lesbian' tag is wrong, since lesbian
    content normally credits two or more female performers in the title. Applies
    regardless of studio, including Independent Content: solo indie creators are
    exactly the kind of single-writer/no-partner case this should also catch. This is
    a review/cataloging collection only: it never touches '01: Activity: Lesbian'
    membership itself."""
    ctx = build_context(args)
    collection = _target_collection(ctx, args.collection)
    lesbian_members = ctx.search(filters=in_collection(LESBIAN_COLLECTION), reload=True)
    matches = [video for video in lesbian_members if len(getattr(video, "writers", None) or []) == 1]
    match_keys = {video.ratingKey for video in matches}
    to_add = [video for video in matches if not has_collection(video, collection.title)]
    current_members = ctx.search(filters=in_collection(collection.title), reload=True)
    to_remove = [video for video in current_members if video.ratingKey not in match_keys]
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    for video in to_remove:
        print(warn(f"'{video.title}' needs to be removed from '{collection.title}'"))
    added = add_items(collection, to_add, dry_run=args.dry_run)
    removed = remove_items(collection, to_remove, dry_run=args.dry_run)
    print(info(f"{added} collections added.{dry_run_note(args)}"))
    print(info(f"{removed} collections removed.{dry_run_note(args)}"))
    return 0


def _cumshot_absent_exclusion_names(section: Any) -> set[str]:
    # Live prefix match against Plex's actual current collections, not the static
    # _EXISTING_CATEGORY_RENAMES migration table - that table only lists Cumshot collections
    # that happened to exist under an old "01: Category: X" name before being renamed, so any
    # Cumshot collection created directly (never renamed from Category) was invisible to it.
    # Confirmed live (2026-09-13): only 15 of 42 real "01: Cumshot: " collections were ever in
    # that rename table, so the previous approach missed the other 27 both for flagging
    # (false positives) and for un-flagging once a video was properly tagged.
    cumshot_names = {str(c.title) for c in section.collections() if str(c.title).startswith("01: Cumshot: ")}
    # No cumshot to expect: nothing sexual, or no male performer. FF Only and FFF+ need no entry
    # because mass_process.sh copies both into Female Only before this runs; Solo has its own
    # because Solo and Female Only contradict each other. Lesbian is an activity that also
    # happens in scenes with men, so it says nothing about who is present.
    excluded_names = {
        composition_collection("Solo"),
        composition_collection("Female Only"),
        "01: Category: Non-Sexual",
    }
    return cumshot_names | excluded_names


def sync_cumshot_absent(args: argparse.Namespace) -> int:
    """Flag sexual, non-female-only videos with no Cumshot-collection membership for review -
    likely either missing a cumshot tag entirely or a case the exclusions below should have
    caught but didn't. This is a review/cataloging collection only: it never touches Cumshot
    collection membership itself."""
    ctx = build_context(args)
    excluded_names = _cumshot_absent_exclusion_names(ctx.section)
    collection = _target_collection(ctx, args.collection)
    exclusion_filters = [not_in_collection(name) for name in sorted(excluded_names)]
    to_add = ctx.search(filters=and_filter(*exclusion_filters, not_in_collection(collection.title)), reload=True)
    current_members = ctx.search(filters=in_collection(collection.title), reload=True)
    to_remove = [video for video in current_members if collection_titles(video) & excluded_names]
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{collection.title}'"))
    for video in to_remove:
        print(warn(f"'{video.title}' needs to be removed from '{collection.title}'"))
    added = add_items(collection, to_add, dry_run=args.dry_run)
    removed = remove_items(collection, to_remove, dry_run=args.dry_run)
    print(info(f"{added} collections added.{dry_run_note(args)}"))
    print(info(f"{removed} collections removed.{dry_run_note(args)}"))
    return 0


def _collections_by_title(section: Any) -> dict[str, Any]:
    return {str(collection.title): collection for collection in section.collections()}


def _members(collections: dict[str, Any], title: str) -> dict[Any, Any]:
    collection = collections.get(title)
    if collection is None:
        print(warn(f"Collection '{title}' not found - treating it as empty."))
        return {}
    return {video.ratingKey: video for video in collection.items()}


def _sync_review_collection(
    ctx: PlexContext, collections: dict[str, Any], title: str, matches: dict[Any, Any], *, dry_run: bool
) -> None:
    """Make the regular collection `title` hold exactly `matches`, ordered by title."""
    note = dry_run_note(argparse.Namespace(dry_run=dry_run))
    ordered = sorted(matches.values(), key=lambda video: str(video.title))
    collection = collections.get(title)
    if collection is None:
        # Plex cannot create a regular collection with nothing in it.
        added = create_collection(ctx.section, title=title, items=ordered, dry_run=dry_run) if ordered else 0
        print(info(f"{added} videos added to new collection '{title}'.{note}"))
        return
    sort_collection_by_title(collection, dry_run=dry_run)
    current = {video.ratingKey: video for video in collection.items()}
    to_add = [video for video in ordered if video.ratingKey not in current]
    to_remove = [video for key, video in current.items() if key not in matches]
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{title}'"))
    for video in to_remove:
        print(warn(f"'{video.title}' needs to be removed from '{title}'"))
    added = add_items(collection, to_add, dry_run=dry_run)
    removed = remove_items(collection, to_remove, dry_run=dry_run)
    print(info(f"{added} collections added, {removed} removed from '{title}'.{note}"))


def _sync_missing_category_collection(
    ctx: PlexContext,
    *,
    title: str,
    category_prefix: str,
    additional_exclusions: set[str],
    dry_run: bool,
    keep: Callable[[Any], bool] | None = None,
    replace_smart: bool = True,
) -> int:
    """Keep a regular review collection equal to videos with no category under a prefix.

    `keep` narrows the videos further, for conditions a Plex filter cannot express.
    """
    collections = _collections_by_title(ctx.section)
    collection = collections.get(title)
    if collection is not None and collection.smart and not replace_smart:
        print(fail(f"'{title}' is a smart collection. Rename it first, so this can be a regular one."))
        return 1
    category_names = {name for name in collections if name.startswith(category_prefix)}
    excluded_names = (category_names | additional_exclusions) & collections.keys()
    filters = and_filter(*(not_in_collection(name) for name in sorted(excluded_names)))
    matches = {
        video.ratingKey: video for video in ctx.search(filters=filters, reload=True) if keep is None or keep(video)
    }

    if collection is not None and collection.smart:
        locked_members = [video for video in collection.items() if LOCKED_COLLECTION in collection_titles(video)]
        if locked_members:
            print(fail(f"Cannot replace smart collection '{title}': it contains {len(locked_members)} locked videos."))
            return 1
        print(warn(f"Replacing smart collection '{title}' with a regular collection."))
        delete_collection(collection, dry_run=dry_run)
        collections.pop(title)

    _sync_review_collection(ctx, collections, title, matches, dry_run=dry_run)
    return 0


def _sync_no_hair_color_indie_collection(ctx: PlexContext, collections: dict[str, Any], *, dry_run: bool) -> int:
    """Make the Indie hair-color review collection refine the regular base collection."""
    base_key = collection_filter_key(ctx.section, NO_HAIR_COLOR_REVIEW_COLLECTION)
    filters = and_filter({"collection": base_key}, {"studio": "Independent"})
    collection = collections.get(NO_HAIR_COLOR_INDIE_COLLECTION)
    if collection is None:
        create_smart_collection(
            ctx.section,
            title=NO_HAIR_COLOR_INDIE_COLLECTION,
            sort="titleSort",
            filters=filters,
            dry_run=dry_run,
        )
        print(
            info(
                f"Created smart collection '{NO_HAIR_COLOR_INDIE_COLLECTION}'.{dry_run_note(argparse.Namespace(dry_run=dry_run))}"
            )
        )
        return 0
    if not collection.smart:
        print(fail(f"Cannot retarget '{NO_HAIR_COLOR_INDIE_COLLECTION}': it is not a smart collection."))
        return 1

    current_filters = collection.filters().get("filters", {})
    if current_filters != filters:
        locked_members = [video for video in collection.items() if LOCKED_COLLECTION in collection_titles(video)]
        if locked_members:
            print(
                fail(
                    f"Cannot retarget '{NO_HAIR_COLOR_INDIE_COLLECTION}': "
                    f"it contains {len(locked_members)} locked videos."
                )
            )
            return 1
        update_smart_collection_filters(
            collection,
            section=ctx.section,
            sort=collection.filters().get("sort", "titleSort"),
            filters=filters,
            dry_run=dry_run,
        )
        print(info(f"Retargeted '{NO_HAIR_COLOR_INDIE_COLLECTION}' to '{NO_HAIR_COLOR_REVIEW_COLLECTION}'."))
    return 0


def sync_no_composition(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    return _sync_missing_category_collection(
        ctx,
        title=args.collection,
        category_prefix=COMPOSITION_PREFIX,
        additional_exclusions={NON_SEXUAL_COLLECTION},
        dry_run=args.dry_run,
    )


def _sync_writer_count_no_composition(args: argparse.Namespace, wanted: Callable[[int], bool]) -> int:
    """Keep a review collection of uncomposed videos whose writer count satisfies `wanted`."""
    ctx = build_context(args)
    return _sync_missing_category_collection(
        ctx,
        title=args.collection,
        category_prefix=COMPOSITION_PREFIX,
        additional_exclusions={NON_SEXUAL_COLLECTION},
        dry_run=args.dry_run,
        keep=lambda video: wanted(len(getattr(video, "writers", None) or [])),
        replace_smart=False,
    )


def sync_single_writer_no_composition(args: argparse.Namespace) -> int:
    return _sync_writer_count_no_composition(args, lambda count: count == 1)


def sync_multi_writer_no_composition(args: argparse.Namespace) -> int:
    return _sync_writer_count_no_composition(args, lambda count: count >= 2)


def sync_no_hair_color(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    result = _sync_missing_category_collection(
        ctx,
        title=args.collection,
        category_prefix=HAIR_COLOR_PREFIX,
        additional_exclusions={NON_SEXUAL_COLLECTION},
        dry_run=args.dry_run,
    )
    if result:
        return result
    if args.collection != NO_HAIR_COLOR_REVIEW_COLLECTION:
        return 0
    collections = _collections_by_title(ctx.section)
    return _sync_no_hair_color_indie_collection(ctx, collections, dry_run=args.dry_run)


def sync_comp_conflicts(args: argparse.Namespace) -> int:
    """Keep the All Conflicts collection equal to every video in any conflicting pair."""
    ctx = build_context(args)
    collections = _collections_by_title(ctx.section)
    pairs = conflict_pairs()
    sources = dict.fromkeys(title for pair in pairs for title in (pair.first, pair.second))
    _require_regular(collections.get(ALL_CONFLICTS_COLLECTION))
    members = {title: _members(collections, title) for title in sources}
    matches = {
        key: members[pair.first][key] for pair in pairs for key in members[pair.first].keys() & members[pair.second]
    }
    _sync_review_collection(ctx, collections, ALL_CONFLICTS_COLLECTION, matches, dry_run=args.dry_run)
    return 0


def sync_fff_orgy_review(args: argparse.Namespace) -> int:
    """Flag FFF+ orgies crediting fewer than 4 writers. A "TBD" writer stands for any number of
    unidentified performers, so those are not flagged."""
    ctx = build_context(args)
    collections = _collections_by_title(ctx.section)
    _require_regular(collections.get(FFF_ORGY_REVIEW_COLLECTION))
    fff = _members(collections, composition_collection("FFF+"))
    orgy = _members(collections, composition_collection("Orgy"))
    matches = {}
    for key in fff.keys() & orgy:
        video = reload_if_partial(fff[key])
        writers = [str(writer).strip() for writer in getattr(video, "writers", None) or []]
        if len(writers) < 4 and not any(writer.upper() == "TBD" for writer in writers):
            matches[key] = video
    _sync_review_collection(ctx, collections, FFF_ORGY_REVIEW_COLLECTION, matches, dry_run=args.dry_run)
    return 0


def create_comp_reviews(args: argparse.Namespace) -> int:
    """Create the smart collection for each conflicting pair that doesn't have one yet."""
    ctx = build_context(args)
    collections = _collections_by_title(ctx.section)
    created = 0
    for pair in conflict_pairs():
        if pair.title in collections:
            continue
        missing = [title for title in (pair.first, pair.second) if title not in collections]
        if missing:
            print(warn(f"Skipping '{pair.title}' - missing collection(s): {', '.join(missing)}"))
            continue
        print(warn(f"Creating smart collection '{pair.title}'"))
        create_smart_collection(
            ctx.section,
            title=pair.title,
            sort="titleSort",
            filters=and_filter(in_collection(pair.first), in_collection(pair.second)),
            dry_run=args.dry_run,
        )
        created += 1
    print(ok(f"Newly created comp review smart collections: {created}{dry_run_note(args)}"))
    return 0


def set_studio_for_title_matches(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    changed = 0
    matched = 0
    for video in ctx.all_videos():
        if args.pattern.lower() not in video.title.lower():
            continue
        reload_if_partial(video, force=True)
        if args.require_writer and not video_has_exact_writer(video, args.pattern):
            continue
        if args.skip_scenes and is_scene(video):
            continue
        matched += 1
        if not getattr(video, "studio", None):
            print(warn(f"'{video.title}' needs to be added to '{args.studio}'"))
            if set_studio(video, args.studio, dry_run=args.dry_run):
                changed += 1
        elif video.studio == args.studio:
            print(info(f"'{video.title}' is already part of '{args.studio}'"))
        else:
            print(warn(f"'{video.title}' already belongs to studio '{video.studio}', skipping."))
    print(info(f"{matched} matches found, {changed} studios added.{dry_run_note(args)}"))
    return 0


def set_independent_for_writers_file(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    writers = read_writer_file(args.file)
    results = ctx.search(studio__exact="", sort="titleSort", reload=False)
    changed = 0
    for video in results:
        if not any(writer.lower() in video.title.lower() for writer in writers):
            continue
        reload_if_partial(video)
        if is_scene(video):
            continue
        matched_writer = next((writer for writer in writers if video_has_exact_writer(video, writer)), None)
        if matched_writer:
            print(
                warn(f"'{video.title}' needs to be added to '{INDEPENDENT_STUDIO}' based on writer '{matched_writer}'")
            )
            if set_studio(video, INDEPENDENT_STUDIO, dry_run=args.dry_run):
                changed += 1
    print(info(f"{changed} studios added.{dry_run_note(args)}"))
    return 0


def rename_studio(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    results = ctx.search(studio__exact=args.old, sort="titleSort", reload=True)
    changed = 0
    for video in results:
        print(warn(f"'{video.title}' needs studio rename '{args.old}' -> '{args.new}'"))
        if set_studio(video, args.new, dry_run=args.dry_run):
            changed += 1
    print(info(f"{changed} videos updated.{dry_run_note(args)}"))
    return 0


def list_videos(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    videos: list[Any]
    if args.search_title:
        videos = ctx.search(filters=title_contains(args.search_title), reload=True)
    elif args.collection:
        videos = list(ctx.collection(args.collection).items())
        for video in videos:
            reload_if_partial(video)
    elif args.studio:
        videos = ctx.search(studio__exact=args.studio, sort="titleSort", reload=True)
    elif args.writer:
        videos = ctx.search(filters={"writer": args.writer}, reload=True)
    elif args.no_studio:
        videos = ctx.search(studio__exact="", sort="titleSort", reload=False)
    else:
        videos = ctx.all_videos(reload=args.reload)

    regex = re.compile(args.regex, re.IGNORECASE) if args.regex else None
    for video in videos:
        if args.title and args.title.lower() not in video.title.lower():
            continue
        if args.startswith and not video.title.lower().startswith(args.startswith.lower()):
            continue
        if regex and not regex.search(video.title):
            continue
        if args.no_title_spaces and " - " not in video.title or not args.no_title_spaces:
            print_title(video)
    return 0


def list_collections(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    for collection in ctx.section.collections():
        reload_if_partial(collection)
        title = str(collection.title)
        if args.pattern and args.pattern.lower() not in title.lower():
            continue
        if getattr(args, "no_count", False):
            print(title)
            continue
        try:
            count = len(collection.items())
        except Exception:
            count = 0
        print(f"{count:4}: {title}")
    return 0


def list_studios(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    counts: Counter[str] = Counter()
    for video in ctx.all_videos():
        reload_if_partial(video)
        studio = getattr(video, "studio", None) or ""
        if studio:
            counts[studio] += 1
    for studio, count in sorted(counts.items()):
        if args.pattern and args.pattern.lower() not in studio.lower():
            continue
        print(f"{count:4}: {studio}")
    return 0


def list_writers(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    counts: Counter[str] = Counter()
    videos = list(ctx.collection(args.collection).items()) if args.collection else ctx.all_videos()
    for video in videos:
        reload_if_partial(video)
        for writer in getattr(video, "writers", []) or []:
            counts[str(writer)] += 1
    for writer, count in sorted(counts.items()):
        print(f"{count:4}: {writer}")
    return 0


def _mark_watched_videos(videos: list[Any], args: argparse.Namespace, *, description: str) -> int:
    matched = len(videos)
    already_watched = 0
    changed = 0
    for video in videos:
        reload_if_partial(video)
        if getattr(video, "viewCount", 0):
            already_watched += 1
            continue
        mark_watched(video, dry_run=args.dry_run)
        changed += 1
        print_title(video)
    action = "would mark" if args.dry_run else "marked"
    print(
        info(f"{action.title()} {changed} of {matched} {description} as watched ({already_watched} already watched).")
    )
    return 0


def mark_watched_for_writers(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    wanted = {name.casefold() for name in args.writers}
    matches = []
    for video in ctx.all_videos():
        reload_if_partial(video, force=True)
        video_writers = {str(writer).strip().casefold() for writer in getattr(video, "writers", []) or []}
        if wanted.intersection(video_writers):
            matches.append(video)
    return _mark_watched_videos(matches, args, description="matching videos")


def mark_watched_for_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    collection = ctx.collection(args.collection)
    return _mark_watched_videos(
        list(collection.items()), args, description=f"videos in collection '{collection.title}'"
    )


def list_studio_writers(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    counts: Counter[str] = Counter()
    for video in ctx.search(studio__exact=args.studio, sort="titleSort", reload=True):
        for writer in getattr(video, "writers", []) or []:
            counts[str(writer)] += 1
    for writer, count in sorted(counts.items()):
        print(f"{count:4}: {writer}")
    return 0


def list_special(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    if args.kind == "duplicates":
        # Output shape (file paths, not titles) differs from every other kind below, so it
        # returns directly rather than joining the shared `print_title` loop at the bottom.
        for video in ctx.section.search(duplicate=True):
            reload_if_partial(video)
            paths = [
                _translate_path(str(part.file), args.base_dir)
                for media in getattr(video, "media", None) or []
                for part in getattr(media, "parts", None) or []
                if part.file
            ]
            if not paths:
                continue
            print(f"{video.title}:")
            for path in paths:
                print(f"  {path}")
        return 0

    if args.kind == "uncategorized" or args.kind == "no-composition":
        excluded = [not_in_collection(name) for name in EXCLUDED_COMPOSITION_COLLECTIONS]
        videos = ctx.search(filters=and_filter(*excluded), reload=False)
    elif args.kind == "no-hair":
        excluded = [not_in_collection(name) for name in EXCLUDED_HAIR_COLLECTIONS]
        videos = ctx.search(filters=and_filter(*excluded), reload=False)
    elif args.kind == "uncollected":
        videos = [video for video in ctx.all_videos(reload=True) if not collection_titles(video)]
    elif args.kind == "merged":
        videos = [video for video in ctx.all_videos(reload=True) if len(getattr(video, "guids", []) or []) > 1]
    elif args.kind == "potential-indie":
        videos = [
            video
            for video in ctx.all_videos()
            if not is_scene(video) and not getattr(video, "studio", None) and " - " in video.title
        ]
    elif args.kind == "multi-f-without-category":
        # Checks the composition family specifically rather than all of
        # CATEGORY_TAXONOMY_PREFIXES: this is asking "no composition tag yet".
        videos = [
            video
            for video in ctx.all_videos(reload=True)
            if len(writers_from_title(video.title)) > 1
            and not any(title.startswith(COMPOSITION_PREFIX) for title in collection_titles(video))
        ]
    else:
        raise ValueError(f"Unsupported special list kind: {args.kind}")

    for video in videos:
        print_title(video)
    return 0


def set_writers_from_titles(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    changed = 0
    videos = ctx.all_videos()
    for index, video in enumerate(videos, 1):
        reload_if_partial(video)
        missing = missing_title_writers(video)
        if missing:
            print(warn(f"{progress_prefix(index, len(videos))}Adding writers to '{video.title}': {', '.join(missing)}"))
            if add_writer(video, writers_from_title(video.title), dry_run=args.dry_run):
                changed += 1
    print(ok(f"{changed} videos updated.{dry_run_note(args)}"))
    return 0


def rename_writer(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    videos = ctx.search(filters={"writer": args.old}, reload=True)
    changed = 0
    for index, video in enumerate(videos, 1):
        print(
            warn(f"{progress_prefix(index, len(videos))}Renaming writer on '{video.title}': {args.old} -> {args.new}")
        )
        new_title = replace_writer_in_title(video.title, args.old, args.new)
        rename_title(video, new_title, dry_run=args.dry_run)
        remove_writer(video, [args.old], dry_run=args.dry_run)
        if not args.dry_run:
            # plexapi's addWriter rebuilds the full tag list from the object's locally
            # cached `writers` property - without reloading here, it would still see OLD
            # in that cache (removeWriter's edit call doesn't refresh it) and resend it
            # alongside NEW, silently undoing the removal above. Real bug found live: a
            # 78-item Unknown->TBD migration left every video with both "Unknown" and
            # "TBD" as writers until this reload was added.
            video.reload()
        if add_writer(video, [args.new], dry_run=args.dry_run):
            changed += 1
    print(ok(f"{changed} videos updated.{dry_run_note(args)}"))
    return 0


def _generated_studio_filter_values(collections: list[Any]) -> dict[str, set[str]]:
    """Return the studio spellings used by existing auto-generated smart collections.

    Studio is a free-text Plex field, so its filter vocabulary can contain values that differ
    only by case. The collection's actual filter is the authority here, not its title: using the
    title would be wrong for the specially named ``02: Independent Content`` collection and for
    any collection whose display title was edited independently of its filter.
    """
    values: dict[str, set[str]] = {}
    standard_prefix = "02: studio: "
    independent_title = f"02: {INDEPENDENT_STUDIO}".casefold()
    for collection in collections:
        title = str(collection.title)
        if title.casefold() != independent_title and not title.casefold().startswith(standard_prefix):
            continue
        reload_if_partial(collection)
        if not getattr(collection, "smart", False):
            continue
        try:
            conditions = collection.filters().get("filters", {})
        except Exception as exc:
            print(warn(f"Unable to read smart collection filters for '{title}': {exc}"))
            continue
        if not isinstance(conditions, dict) or set(conditions) != {"studio"}:
            continue
        studio = conditions["studio"]
        if isinstance(studio, str) and studio.strip():
            values.setdefault(studio.strip().casefold(), set()).add(studio.strip())
    return values


def _canonical_studio_spellings(videos: list[Any], collections: list[Any]) -> tuple[dict[str, str], set[str]]:
    """Choose one non-arbitrary spelling for every case-insensitive studio group.

    Surrounding whitespace is never part of a spelling: it is stripped before grouping.

    An existing generated smart collection's filter wins. For a brand-new studio with multiple
    spellings, use the uniquely most common spelling already present in the library. A tie is
    deliberately left unresolved so an unattended run never imposes an arbitrary case style.
    """
    counts_by_folded: dict[str, Counter[str]] = {}
    for video in videos:
        value = str(getattr(video, "studio", None) or "").strip()
        if value:
            counts_by_folded.setdefault(value.casefold(), Counter())[value] += 1

    collection_values = _generated_studio_filter_values(collections)
    canonical: dict[str, str] = {}
    unresolved: set[str] = set()
    for folded, counts in counts_by_folded.items():
        filter_values = collection_values.get(folded, set())
        if len(filter_values) == 1:
            canonical[folded] = next(iter(filter_values))
            continue
        if len(filter_values) > 1:
            ranked_filters = sorted(
                ((value, counts.get(value, 0)) for value in filter_values), key=lambda item: (-item[1], item[0])
            )
            if ranked_filters[0][1] > ranked_filters[1][1]:
                canonical[folded] = ranked_filters[0][0]
                choices = ", ".join(f"{value!r} ({count})" for value, count in ranked_filters)
                print(
                    warn(
                        "Smart collection studio filters differ only by case; "
                        f"using the uniquely most common library spelling: {choices}."
                    )
                )
                continue
            choices = ", ".join(f"{value!r} ({count})" for value, count in ranked_filters)
            print(
                warn(
                    f"Conflicting smart collection studio filters have no unique library majority: {choices}; skipping."
                )
            )
            unresolved.add(folded)
            continue

        ranked = counts.most_common()
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            choices = ", ".join(f"{value!r} ({count})" for value, count in ranked)
            print(warn(f"Studio spellings differ only by case with no unique majority: {choices}; skipping."))
            unresolved.add(folded)
            continue
        canonical[folded] = ranked[0][0]
    return canonical, unresolved


def sync_smart_collections(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    videos = ctx.all_videos(reload=True)
    collections = list(ctx.section.collections())
    canonical_studios, unresolved_studios = _canonical_studio_spellings(videos, collections)
    studios: set[str] = set()
    writers: set[str] = set()
    normalized = 0
    for video in videos:
        current = str(getattr(video, "studio", None) or "")
        if current.strip():
            folded = current.strip().casefold()
            if folded not in unresolved_studios:
                canonical = canonical_studios[folded]
                if current != canonical:
                    print(warn(f"Normalizing studio for '{video.title}': {current!r} -> {canonical!r}"))
                    if set_studio(video, canonical, dry_run=args.dry_run):
                        normalized += 1
                studios.add(canonical)
        for writer in getattr(video, "writers", []) or []:
            writers.add(str(writer).strip())
    existing = {str(collection.title).casefold() for collection in collections}
    created = 0
    for studio in sorted(studios):
        title = f"02: {studio}" if studio == INDEPENDENT_STUDIO else f"02: Studio: {studio}"
        if title.casefold() not in existing:
            print(warn(f"Creating smart collection '{title}'"))
            create_smart_collection(
                ctx.section,
                title=title,
                sort="titleSort:asc",
                filters={"studio": studio},
                dry_run=args.dry_run,
            )
            created += 1
            existing.add(title.casefold())
    for writer in sorted(writers):
        title = f"03: Star: {writer}"
        if title.casefold() not in existing:
            print(warn(f"Creating smart collection '{title}'"))
            create_smart_collection(
                ctx.section,
                title=title,
                sort="titleSort:asc",
                filters={"writer": writer},
                dry_run=args.dry_run,
            )
            created += 1
            existing.add(title.casefold())
    print(ok(f"Studio values normalized: {normalized}{dry_run_note(args)}"))
    print(ok(f"Newly created smart collections: {created}{dry_run_note(args)}"))
    return 0


def set_writers_and_sync(args: argparse.Namespace) -> int:
    set_writers_from_titles(args)
    return sync_smart_collections(args)


def _require_inventory_config(args: argparse.Namespace) -> Any:
    config = load_inventory_config(args.config)
    if config is None:
        raise ValueError(
            "No [inventory] section configured. Add an [inventory] section with at least "
            "'url' to the config file to use inventory commands."
        )
    return config


def inventory_snapshot(args: argparse.Namespace) -> int:
    from plexadm.inventory import take_snapshot

    ctx = build_context(args)
    config = _require_inventory_config(args)

    stash = None
    if getattr(args, "with_stash_ids", True):
        from plexadm.config import load_config
        from plexadm.stash import StashClient

        cfg = load_config(args.config)
        if not cfg.stash_endpoint:
            # Config file presence is the sole gate here, not --stash-endpoint: enabled-by-
            # default Stash correlation shouldn't silently start hitting an endpoint nobody
            # configured just because it was passed on the command line for some other reason.
            # Only warn if a flag suggests the user was actually trying to force it - a plain
            # "no [stash] config at all" run stays silent, since skipping is just the default
            # behavior working as intended.
            if getattr(args, "stash_endpoint", None):
                print(
                    warn(
                        "Stash is not configured in the config file - ignoring --stash-endpoint "
                        "and skipping Stash correlation. Add stashEndpoint to your config to "
                        "enable it by default."
                    )
                )
        else:
            stash = StashClient(getattr(args, "stash_endpoint", None) or cfg.stash_endpoint)

    count = take_snapshot(ctx, config, dry_run=args.dry_run, stash=stash)
    print(ok(f"{count} video snapshots written to '{config.index}'.{dry_run_note(args)}"))
    return 0


def inventory_diff(args: argparse.Namespace) -> int:
    from plexadm.inventory import diff_snapshots

    config = _require_inventory_config(args)
    audit_index = None
    if not args.no_attribution:
        logging_config = load_logging_config(args.config)
        if logging_config.sink == "opensearch" and logging_config.opensearch is not None:
            audit_index = logging_config.opensearch.index

    run_a, run_b, changes = diff_snapshots(config, run_a=args.run_a, run_b=args.run_b, audit_index=audit_index)
    print(info(f"Comparing snapshot '{run_a}' -> '{run_b}'"))
    if not changes:
        print(ok("No collection membership changes between these snapshots."))
        return 0

    for change in sorted(changes, key=lambda c: c.title):
        marker = "" if change.attributed else " [UNATTRIBUTED - no matching plexadm-audit event]"
        if change.added:
            print(warn(f"'{change.title}' gained: {', '.join(change.added)}{marker}"))
        if change.removed:
            print(warn(f"'{change.title}' lost: {', '.join(change.removed)}{marker}"))
    unattributed = sum(1 for change in changes if not change.attributed)
    print(info(f"{len(changes)} videos changed, {unattributed} with at least one unattributed change."))
    return 0


def _reference_dir() -> Path:
    """Where to read the writer reference files from."""
    if configured := os.environ.get("PLEXADM_REFERENCE_DIR"):
        return Path(configured)
    # A directory holding only earlier exports must not hide the real writer files.
    candidates = (Path("reference"), CHECKOUT_REFERENCE_DIR, INSTALLED_REFERENCE_DIR)
    return next(
        (path for path in candidates if all((path / name).is_file() for name in REQUIRED_WRITER_FILES)),
        Path("reference"),
    )


def _output_dir() -> Path:
    """Where exports and reports go. Never the installed directory, which isn't writable."""
    if configured := os.environ.get("PLEXADM_REFERENCE_DIR"):
        return Path(configured)
    return next((path for path in (Path("reference"), CHECKOUT_REFERENCE_DIR) if path.is_dir()), Path("reference"))


def _write_new_file(path: Path, content: str) -> Path:
    """Write to `path`, or to a numbered sibling if it exists, and return the path used."""
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate, number = path, 1
    while True:
        try:
            with candidate.open("x", encoding="utf-8") as handle:
                handle.write(content)
            return candidate
        except FileExistsError:
            number += 1
            candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")


def catalog_export(args: argparse.Namespace) -> int:
    from plexadm.catalog import build_catalog, write_catalog

    output = Path(args.output) if args.output else _output_dir() / DEFAULT_CATALOG_NAME
    catalog = build_catalog(build_context(args))
    write_catalog(catalog, output)
    print(
        ok(
            f"Exported {len(catalog['videos'])} videos, {len(catalog['collections'])} collections and "
            f"{len(catalog['writers'])} writers to {output}"
        )
    )
    return 0


def _default_title_rules() -> Path:
    checkout = Path(__file__).resolve().parents[1] / "scripts" / "set_tags_based_on_title.sh"
    return checkout if checkout.exists() else Path("/usr/local/bin/plexadm-scripts/set_tags_based_on_title.sh")


def catalog_suggest(args: argparse.Namespace) -> int:
    from plexadm.catalog import load_catalog
    from plexadm.suggestion_report import build_report
    from plexadm.suggestions import parse_title_exclusions, parse_title_rules

    reference_dir = Path(args.reference_dir) if args.reference_dir else _reference_dir()
    data_dir = Path(args.reference_dir) if args.reference_dir else _output_dir()
    catalog = load_catalog(Path(args.input) if args.input else data_dir / DEFAULT_CATALOG_NAME)
    rules_path = Path(args.title_rules) if args.title_rules else _default_title_rules()
    rules_script = rules_path.read_text(encoding="utf-8")
    other_hair = {
        name: read_writer_file(reference_dir / name) for name in OTHER_HAIR_FILES if (reference_dir / name).exists()
    }
    report, counts = build_report(
        catalog,
        trans_reference=read_writer_file(reference_dir / REQUIRED_WRITER_FILES[0]),
        redhead_reference=read_writer_file(reference_dir / REQUIRED_WRITER_FILES[1]),
        other_hair_references=other_hair,
        title_rules=parse_title_rules(rules_script),
        title_exclusions=parse_title_exclusions(rules_script),
        min_members=args.min_members,
    )
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(report, encoding="utf-8")
    else:
        # A new file each run, so a report being reviewed or annotated is never overwritten.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = _write_new_file(data_dir / f"taxonomy_suggestions_{stamp}.md", report)
    for name, count in counts.items():
        print(info(f"{name}: {count}"))
    print(ok(f"Suggestion report written to {output}"))
    return 0


def _filters_reference_collection(node: Any, target_key: str) -> bool:
    """Recursively check whether a smart collection's parsed filter tree (as returned by
    plexapi's `Collection.filters()`) contains a "collection" condition matching target_key,
    however deep it's nested inside "and"/"or" groups."""
    if isinstance(node, dict):
        if str(node.get("collection")) == target_key:
            return True
        return any(_filters_reference_collection(value, target_key) for value in node.values())
    if isinstance(node, list):
        return any(_filters_reference_collection(item, target_key) for item in node)
    return False


def retarget_writer_ppv(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    old = _target_collection(ctx, args.old_collection)
    new = _target_collection(ctx, args.new_collection)

    # Resolve OLD's smart-filter ID before mutating anything below. Plex stops offering an
    # empty collection as a "collection" filter choice at all - confirmed live: emptying "01:
    # Rin PPV" via the removal step further down made this same lookup fail immediately
    # afterward with "No collection filter choice found". Resolving it first, while OLD still
    # has members, is what makes the later smart-collection retarget step possible at all.
    old_key = collection_filter_key(ctx.section, old.title)

    items = list(old.items())
    to_add = [video for video in items if not has_collection(video, new.title)]
    for video in to_add:
        print(warn(f"'{video.title}' needs to be added to '{new.title}'"))
    added = add_items(new, to_add, dry_run=args.dry_run)
    for video in items:
        print(warn(f"'{video.title}' needs to be removed from '{old.title}'"))
    removed = remove_items(old, items, dry_run=args.dry_run)
    print(
        info(f"{added} videos added to '{new.title}', {removed} videos removed from '{old.title}'.{dry_run_note(args)}")
    )

    name_needle = args.name_contains.lower()
    retargeted = 0
    for collection in ctx.section.collections():
        reload_if_partial(collection)
        if not collection.smart or name_needle not in str(collection.title).lower():
            continue
        spec = collection.filters()
        conditions = spec.get("filters", {})
        if not _filters_reference_collection(conditions, old_key):
            continue
        if set(conditions.keys()) != {"collection"}:
            print(
                warn(
                    f"'{collection.title}' filter references '{old.title}' but has other "
                    "conditions too - skipping, retarget it by hand."
                )
            )
            continue
        new_filters = {"and": [{"collection": new.title}, {"writer": args.writer}]}
        print(warn(f"Retargeting '{collection.title}' to '{new.title}' + writer '{args.writer}'"))
        update_smart_collection_filters(
            collection, section=ctx.section, sort=spec.get("sort"), filters=new_filters, dry_run=args.dry_run
        )
        retargeted += 1
    print(info(f"{retargeted} smart collections retargeted.{dry_run_note(args)}"))
    return 0


def clone_smart_collection(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    source = ctx.collection(args.source)
    if not source.smart:
        print(fail(f"'{source.title}' is not a smart collection - clone only supports smart collections."))
        return 1
    spec = source.filters()
    conditions = spec.get("filters", {})
    extra = json.loads(args.add_filter)
    _reject_smart_collection_filters(ctx.section, extra)
    combined = and_filter(conditions, extra) if conditions else extra
    print(info(f"Cloning '{source.title}' -> '{args.target}' with extra filter {extra}"))
    create_smart_collection(
        ctx.section, title=args.target, sort=spec.get("sort"), filters=combined, dry_run=args.dry_run
    )
    print(info(f"Created smart collection '{args.target}'.{dry_run_note(args)}"))
    return 0


def rename_collections(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    pattern = re.compile(args.pattern)
    changed = 0
    for collection in ctx.section.collections():
        reload_if_partial(collection)
        new_title = pattern.sub(args.replacement, collection.title)
        if new_title != collection.title:
            print(warn(f"Renaming '{collection.title}' to '{new_title}'"))
            rename_collection(collection, new_title, dry_run=args.dry_run)
            changed += 1
    print(info(f"{changed} collections renamed.{dry_run_note(args)}"))
    return 0


SCENE_BASE_DIR = "/data/NSFW Scenes/"


def _rename_candidates(ctx: PlexContext, filter_text: str | None) -> Iterator[tuple[Any, list[str]]]:
    """Yield (video, locations) for every video whose on-disk filename doesn't match its title.

    Shared between `list renames` (reporting) and `tools rename-gen-script` (script
    generation) so the two can never drift on what counts as a mismatch.
    """
    for video in ctx.all_videos():
        locations = getattr(video, "locations", []) or []
        if not locations:
            continue

        if filter_text:
            haystack = [video.title] + locations
            if not any(filter_text in entry for entry in haystack):
                continue

        filename = Path(locations[0]).name
        match_found = any(video.title in location for location in locations)

        if (
            " - Message " in filename
            or " - Post " in filename
            or "PPV" in filename
            or " PPV " in locations[0]
            or "?" in video.title
            or not video.title.isascii()
        ):
            match_found = True

        has_location_mismatch = any(video.title not in location for location in locations)
        needs_review = len(locations) > 1 and has_location_mismatch

        if not match_found or needs_review:
            yield video, locations


def _rename_target(video: Any, locations: list[str], base_dir: str) -> tuple[str, str, str]:
    old_location = locations[0].replace(base_dir, "")
    new_fname = f"{video.title}.mp4"
    first_writer = new_fname.split(" - ", 1)[0].split(",")[0]
    return old_location, new_fname, first_writer


def list_renames(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    for video, locations in _rename_candidates(ctx, args.filter_text):
        old_location, new_fname, first_writer = _rename_target(video, locations, args.base_dir)
        if len(locations) > 1:
            print(f"WARNING: {video.title} has multiple locations!")
            for location in locations:
                print(f"  {location}")
            print("")
        else:
            print(f"{old_location} -> {first_writer}/{new_fname}")

    return 0


def rename_gen_script(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    for video, locations in _rename_candidates(ctx, args.filter_text):
        if len(locations) > 1:
            # Ambiguous which location to move - same skip `list renames` flags as a WARNING
            # instead of generating a (possibly wrong) `mv` command for it.
            continue
        old_location, new_fname, first_writer = _rename_target(video, locations, args.base_dir)
        print(f'mv "{old_location}" "{first_writer}/{new_fname}"')

    return 0


def find_missing_file(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    target = Path(args.path)
    found = False
    for video in ctx.all_videos():
        for location in getattr(video, "locations", []) or []:
            if Path(location) == target:
                found = True
                print_title(video)
    if not found:
        print(fail(f"No Plex item found for {target}"))
        return 1
    return 0


def _titleize_filename_part(text: str) -> str:
    return " ".join(word.capitalize() for word in text.replace("_", " ").split())


def _camel_to_spaced(text: str) -> str:
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", text)


def dlscenes_name(filename: str, *, prefix: str | None = None) -> str:
    match = re.match(r"Scene ([0-9]+) From .*", filename, flags=re.IGNORECASE)
    if not match:
        raise ValueError(f"Could not find a 'Scene N From' prefix in '{filename}'.")

    scene_number = match.group(1)
    start_name = f"{prefix or 'TBD'} - "
    new_name = re.sub(
        rf"^Scene {re.escape(scene_number)} From ",
        start_name,
        filename,
        count=1,
        flags=re.IGNORECASE,
    )
    new_name = re.sub(r" - (?:2160p|1080p|720p|480p|360p|Low)(?=\.mp4$)", "", new_name, flags=re.IGNORECASE)
    new_name = re.sub(r" (?:Volume|Vol) ", " ", new_name, flags=re.IGNORECASE)
    new_name = re.sub(r"(?:Vol|V)([0-9]+)\.mp4$", r"#\1.mp4", new_name, flags=re.IGNORECASE)
    new_name = re.sub(r" ([0-9]+)\.mp4$", r" #\1.mp4", new_name, flags=re.IGNORECASE)
    new_name = re.sub(r"(.*) - (.*) The\.mp4$", r"\1 - The \2.mp4", new_name, flags=re.IGNORECASE)
    return re.sub(r"\.mp4$", f" (Scene #{scene_number}).mp4", new_name, flags=re.IGNORECASE)


def wowgirls_name(filename: str) -> str:
    stem = re.sub(r"\.mp4$", "", filename, flags=re.IGNORECASE)
    stem = re.sub(r"_\d+fps$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"_\d+x\d+$", "", stem, flags=re.IGNORECASE)
    parts = stem.split("_")
    if len(parts) < 2:
        raise ValueError(f"Could not find performer and title segments in '{filename}'.")

    title = _camel_to_spaced(parts[-1])
    writers = [WOWGIRLS_ALIASES.get(_camel_to_spaced(part), _camel_to_spaced(part)) for part in parts[:-1]]
    return f"{', '.join(writers)} - {title}.mp4"


def ultralove_name(filename: str) -> str:
    stem = re.sub(r"\.mp4$", "", filename, flags=re.IGNORECASE)
    title, separator, writer_info = stem.partition("_")
    if not separator:
        raise ValueError(f"Could not find title and performer segments in '{filename}'.")

    writers = []
    for writer_part in writer_info.split("_"):
        if any(character.isdigit() for character in writer_part):
            continue
        titled = _titleize_filename_part(writer_part.replace("-", " "))
        writers.append(ULTRALOVE_ALIASES.get(titled, titled))
    if not writers:
        raise ValueError(f"Could not find any performer segments in '{filename}'.")
    return f"{', '.join(writers)} - {_titleize_filename_part(title.replace('-', ' '))}.mp4"


def detect_naming_scheme(filename: str) -> str | None:
    stem = re.sub(r"\.mp4$", "", Path(filename).name, flags=re.IGNORECASE)
    if re.match(r"^Scene \d+ From ", stem, flags=re.IGNORECASE):
        return "dlscenes"
    if re.search(r"_\d+x\d+_\d+fps$", stem, flags=re.IGNORECASE):
        return "wowgirls"
    if re.search(r"_\d+x\d+$", stem, flags=re.IGNORECASE):
        return "ultralove"
    return None


def _rename_fixed_file(source: Path, new_name: str) -> int:
    if not source.is_file():
        print(fail(f"File '{source}' does not exist."))
        return 1
    target = source.with_name(new_name)
    if target.exists() and target != source:
        print(fail(f"Refusing to overwrite existing file '{target}'."))
        return 1
    print(f"Renaming '{source}' to '{target}'...")
    shutil.move(str(source), str(target))
    return 0


def _fixname_source_exists(source: Path) -> bool:
    if source.is_file():
        return True
    print(fail(f"File '{source}' does not exist."))
    return False


def fix_dlscenes_name(args: argparse.Namespace) -> int:
    source = Path(args.filename)
    if not _fixname_source_exists(source):
        return 1
    try:
        new_name = dlscenes_name(source.name, prefix=args.prefix)
    except ValueError as exc:
        print(fail(str(exc)))
        return 1
    return _rename_fixed_file(source, new_name)


def fix_wowgirls_name(args: argparse.Namespace) -> int:
    source = Path(args.filename)
    if not _fixname_source_exists(source):
        return 1
    try:
        new_name = wowgirls_name(source.name)
    except ValueError as exc:
        print(fail(str(exc)))
        return 1
    return _rename_fixed_file(source, new_name)


def fix_ultralove_name(args: argparse.Namespace) -> int:
    source = Path(args.filename)
    if not _fixname_source_exists(source):
        return 1
    try:
        new_name = ultralove_name(source.name)
    except ValueError as exc:
        print(fail(str(exc)))
        return 1
    return _rename_fixed_file(source, new_name)


def fix_name_auto(args: argparse.Namespace) -> int:
    source = Path(args.filename)
    if not _fixname_source_exists(source):
        return 1
    scheme = detect_naming_scheme(source.name)
    if scheme is None:
        if " - " in source.stem:
            print(info(f"'{source}' already looks like it's in the target format; nothing to do."))
            return 0
        print(fail(f"Could not detect dlscenes, wowgirls, or ultralove naming for '{source}'."))
        return 1

    transform = {
        "dlscenes": lambda name: dlscenes_name(name, prefix=args.prefix),
        "wowgirls": wowgirls_name,
        "ultralove": ultralove_name,
    }[scheme]
    try:
        new_name = transform(source.name)
    except ValueError as exc:
        print(fail(str(exc)))
        return 1
    return _rename_fixed_file(source, new_name)


def gen_ofdl_names(args: argparse.Namespace) -> int:
    mapping = json.loads(Path(args.map_file).read_text(encoding="utf-8"))
    for source, target in sorted(mapping.items()):
        print(f"{source}: {target}")
    return 0


def ofdl_rsync(args: argparse.Namespace) -> int:
    command = ["rsync", "-avh", "--progress", args.source, args.destination]
    print(" ".join(command))
    return subprocess.call(command)


def remove_fps_title(args: argparse.Namespace) -> int:
    source = Path(args.filename)
    target = source.with_name(re.sub(r"_[236][450]fps", "", source.name))
    print(f"Renaming '{source}' to '{target}'...")
    shutil.move(str(source), str(target))
    return 0


def upload_vids(args: argparse.Namespace) -> int:
    for filename in Path.cwd().glob("*.mp4"):
        star_name = filename.name.split("-", 1)[0].split(",", 1)[0].removesuffix(".mp4").strip()
        remote_dir = f"{args.upload_path}/{star_name}"
        remote_file = f"{remote_dir}/{filename.name}"
        subprocess.run(["ssh", args.remote_host, "mkdir", remote_dir], check=False)
        tmp_remote = f"{args.remote_host}:{remote_file}.tmp"
        print(f"Uploading to {tmp_remote} ...")
        subprocess.run(["scp", str(filename), tmp_remote], check=True)
        subprocess.run(["ssh", args.remote_host, "mv", f"{remote_file}.tmp", remote_file], check=True)
        filename.unlink()
    return 0


def print_top(args: argparse.Namespace) -> int:
    ctx = build_context(args)
    if args.source == "categories":
        rows = []
        for collection in ctx.section.collections():
            if any(prefix in collection.title for prefix in CATEGORY_TAXONOMY_PREFIXES):
                reload_if_partial(collection)
                rows.append((len(collection.items()), collection.title))
        for count, title in sorted(rows)[-args.limit :]:
            print(f"{count:4}: {title}")
        return 0

    if args.source == "studios":
        studio_counts: Counter[str] = Counter()
        for video in ctx.all_videos(reload=True):
            if getattr(video, "studio", None):
                studio_counts[video.studio] += 1
        for studio, count in studio_counts.most_common(args.limit):
            print(f"{count:4}: {studio}")
        return 0

    collection = args.collection or (
        UNRATED_COLLECTION if args.source in {"unrated-writers", "unrated-scenes"} else None
    )
    videos = list(ctx.collection(collection).items()) if collection else ctx.search(studio__exact="", sort="titleSort")
    counts: Counter[str] = Counter()
    for video in videos:
        title = video.title
        if args.scenes and "Scene #" not in title:
            continue
        key = title.split(",", 1)[0].split("-", 1)[0].replace("Title: ", "").strip()
        counts[key] += 1
    rows = sorted((count, key) for key, count in counts.items())
    for count, key in rows[-args.limit :]:
        print(f"{count:4}: {key}")
    return 0


FORMATTER = argparse.RawDescriptionHelpFormatter


def add_common_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        metavar="PATH",
        help=(
            "Path to the Plex config file. "
            "If omitted, defaults to ~/.plexconfig.ini, or the path in the "
            "PLEXADM_CONFIG environment variable if set."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        # Real gap found live (2026-07-28): this help text has claimed PLEXADM_DRY_RUN=1 was
        # honored since it was first written, but nothing ever actually read the env var - the
        # flag's default was hardcoded to store_true's usual False. Fixed by resolving the
        # default through resolve_bool_setting instead, the same env-wins-over-config-or-default
        # helper quiet_opensearch_log uses.
        default=resolve_bool_setting("PLEXADM_DRY_RUN", False),
        help=(
            "Report what would be added, removed, or edited without changing Plex. "
            "Also honored via the PLEXADM_DRY_RUN=1 environment variable, so it can be "
            "applied to a whole shell script's worth of plexadm invocations at once."
        ),
    )


def dry_run_note(args: argparse.Namespace) -> str:
    return " (dry run - no changes made)" if getattr(args, "dry_run", False) else ""


def set_func(parser: argparse.ArgumentParser, func: Any) -> None:
    add_common_parser(parser)
    parser.set_defaults(func=func)


def _make_sub(
    sub: Any,
    name: str,
    *,
    help: str,
    description: str | None = None,
    epilog: str | None = None,
) -> argparse.ArgumentParser:
    """Add a subparser with consistent formatting and required descriptions.

    ``help`` is the one-line summary shown in the parent command's listing.
    ``description`` is the longer prose shown when running ``<command> -h``;
    if omitted, ``help`` is reused so the per-command page still has context.
    """
    return sub.add_parser(
        name,
        help=help,
        description=description or help,
        epilog=epilog,
        formatter_class=FORMATTER,
    )


def _add_subparsers(parser: argparse.ArgumentParser, *, dest: str, title: str) -> Any:
    return parser.add_subparsers(
        dest=dest,
        required=True,
        title=title,
        metavar="<command>",
    )


def _attach_dynamic_completers(parser: argparse.ArgumentParser) -> None:
    completers = {
        "COLLECTION": complete_collections,
        "STUDIO": complete_studios,
        "WRITER": complete_writers,
    }
    for action in parser._actions:
        completer = completers.get(action.metavar) if isinstance(action.metavar, str) else None
        if completer is not None:
            action.completer = completer  # type: ignore[attr-defined]
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                _attach_dynamic_completers(subparser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plexadm",
        formatter_class=FORMATTER,
        description=(
            "plexadm administers a Plex video library: listing items, building and\n"
            "maintaining collections, normalising studios and writers, and running\n"
            "miscellaneous file-system tools.\n"
            "\n"
            "All mutation subcommands apply changes immediately unless the subcommand\n"
            "documents another mode. Use `plexadm <command> -h` for command-specific\n"
            "help, or `plexadm <command> <subcommand> -h` to drill down further."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm list videos --collection '01: Composition: Solo'\n"
            "  plexadm collection add-search '01: Prop: Oil' 'Oily'\n"
            "  plexadm studio rename 'Old Studio' 'New Studio'\n"
            "  plexadm smart-collections sync\n"
            "  plexadm top categories --limit 25\n"
            "\n"
            "Run `plexadm <command> -h` for details on any command."
        ),
    )
    # Filesystem-only commands intentionally do not expose Plex configuration
    # flags, but main() still configures the audit sink before dispatch.
    parser.set_defaults(config=None)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show the installed plexadm version and exit.",
    )
    sub = _add_subparsers(parser, dest="command", title="commands")

    _build_list_commands(sub)
    _build_watch_commands(sub)
    _build_collection_commands(sub)
    _build_studio_commands(sub)
    _build_writers_commands(sub)
    _build_smart_collection_commands(sub)
    _build_fixnames_commands(sub)
    _build_tools_commands(sub)
    _build_top_command(sub)
    _build_library_commands(sub)
    _build_stash_commands(sub)
    _build_inventory_commands(sub)
    _build_catalog_commands(sub)
    _build_completion_commands(sub)

    _attach_dynamic_completers(parser)
    return parser


def _build_library_commands(sub: Any) -> None:
    library_parser = _make_sub(
        sub,
        "library",
        help="Scan and manage the configured Plex library.",
        description="Commands for the configured Plex library section.",
        epilog="Example:\n  plexadm library scan",
    )
    library_sub = _add_subparsers(library_parser, dest="library_command", title="library subcommands")
    scan_parser = _make_sub(
        library_sub,
        "scan",
        help="Start a library scan and wait for it to finish.",
        description=(
            "Trigger a scan of the configured Plex library section and wait until that scan's\n"
            "server activity completes."
        ),
        epilog="Example:\n  plexadm library scan",
    )
    set_func(scan_parser, scan_library_command)


def _build_watch_commands(sub: Any) -> None:
    watchall = _make_sub(
        sub,
        "watchall",
        help="Mark videos as watched.",
        description="Update Plex watched status for videos selected by their metadata.",
    )
    watch_sub = _add_subparsers(watchall, dest="watchall_command", title="watchall subcommands")
    writers = _make_sub(
        watch_sub,
        "writers",
        help="Mark videos with any exact writer match as watched.",
        description=(
            "Mark every video whose Plex writer field exactly matches any supplied name as watched. "
            "Already watched videos are skipped. Matching is case-insensitive."
        ),
        epilog="Example:\n  plexadm watchall writers '00 Rin' Rolyat",
    )
    writers.add_argument("writers", nargs="+", metavar="WRITER", help="Exact writer name(s) to match.")
    set_func(writers, mark_watched_for_writers)

    collection = _make_sub(
        watch_sub,
        "collection",
        help="Mark all videos in a regular or smart collection as watched.",
        description=(
            "Mark every video currently in the named regular or smart collection as watched. "
            "Already watched videos are skipped."
        ),
        epilog="Example:\n  plexadm watchall collection '01: Composition: Solo'",
    )
    collection.add_argument("collection", metavar="COLLECTION", help="Exact collection name.")
    set_func(collection, mark_watched_for_collection)


def _build_list_commands(sub: Any) -> None:
    list_parser = _make_sub(
        sub,
        "list",
        help="Read-only inventory commands (videos, collections, studios, writers, renames).",
        description=(
            "Read-only commands that report what is currently in the Plex library.\n"
            "Nothing under `list` mutates Plex state."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm list videos --title 'oil'\n"
            "  plexadm list collections '01: Category'\n"
            "  plexadm list studios\n"
            "  plexadm list writers --collection '01: Composition: Solo'\n"
            "  plexadm list renames --script > rename.sh\n"
            "  plexadm list special uncategorized"
        ),
    )
    list_sub = _add_subparsers(list_parser, dest="list_command", title="list subcommands")

    videos = _make_sub(
        list_sub,
        "videos",
        help="List videos, optionally filtered by title, collection, studio, or writer.",
        description=(
            "Print one line per video that matches the given filters.\n"
            "\n"
            "Filters compose: provide one source filter (--collection, --studio,\n"
            "--writer, --search-title, or --no-studio) and any number of title\n"
            "filters (--title, --startswith, --regex) to narrow the results.\n"
            "With no source filter the entire library is scanned."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm list videos --collection '01: Composition: Solo'\n"
            "  plexadm list videos --studio 'Brazzers' --regex '(?i)\\bpov\\b'\n"
            "  plexadm list videos --writer 'Alice' --no-title-spaces"
        ),
    )
    videos.add_argument(
        "--title",
        metavar="SUBSTRING",
        help="Keep only videos whose title contains this substring (case-insensitive).",
    )
    videos.add_argument(
        "--startswith",
        metavar="PREFIX",
        help="Keep only videos whose title starts with PREFIX (case-insensitive).",
    )
    videos.add_argument(
        "--regex",
        metavar="REGEX",
        help="Keep only videos whose title matches this Python regex (case-insensitive).",
    )
    videos.add_argument(
        "--search-title",
        metavar="TEXT",
        help="Use a Plex server-side title search for TEXT instead of scanning all videos.",
    )
    videos.add_argument(
        "--collection",
        metavar="NAME",
        help="List videos that belong to the named collection.",
    )
    videos.add_argument(
        "--studio",
        metavar="NAME",
        help="List videos with this exact studio.",
    )
    videos.add_argument(
        "--writer",
        metavar="NAME",
        help="List videos with this writer/star.",
    )
    videos.add_argument(
        "--no-studio",
        action="store_true",
        help="List videos that have no studio assigned.",
    )
    videos.add_argument(
        "--no-title-spaces",
        action="store_true",
        help="Skip videos whose title contains ' - ' (the writer/title separator).",
    )
    videos.add_argument(
        "--reload",
        action="store_true",
        help="Force-reload each video's metadata from the Plex server before filtering.",
    )
    set_func(videos, list_videos)

    collections = _make_sub(
        list_sub,
        "collections",
        help="List collections in the library, optionally with item counts.",
        description=(
            "Print '<count>: <name>' for every collection in the library.\n"
            "Pass a substring to filter the collection name (case-insensitive).\n"
            "Use --no-count to print only collection names without loading their videos."
        ),
        epilog=(
            "Examples:\n  plexadm list collections '01: Category'\n  plexadm list collections --no-count '01: Category'"
        ),
    )
    collections.add_argument(
        "pattern",
        nargs="?",
        metavar="PATTERN",
        help="Optional case-insensitive substring filter on collection name.",
    )
    collections.add_argument(
        "--no-count",
        action="store_true",
        help="Print collection names without their video counts.",
    )
    set_func(collections, list_collections)

    studios = _make_sub(
        list_sub,
        "studios",
        help="List studios in the library with the number of videos for each.",
        description=(
            "Print '<count>: <studio>' for every studio that has at least one video.\n"
            "Pass a substring to filter the studio name (case-insensitive)."
        ),
        epilog="Example:\n  plexadm list studios brazzers",
    )
    studios.add_argument(
        "pattern",
        nargs="?",
        metavar="PATTERN",
        help="Optional case-insensitive substring filter on studio name.",
    )
    set_func(studios, list_studios)

    writers = _make_sub(
        list_sub,
        "writers",
        help="List writers/stars with their video counts.",
        description=(
            "Print '<count>: <writer>' for every distinct writer.\n"
            "By default this scans the whole library; restrict it to a single\n"
            "collection with --collection."
        ),
        epilog="Example:\n  plexadm list writers --collection '01: Composition: Solo'",
    )
    writers.add_argument(
        "--collection",
        metavar="NAME",
        help="Restrict the writer count to videos inside this collection.",
    )
    set_func(writers, list_writers)

    studio_writers = _make_sub(
        list_sub,
        "studio-writers",
        help="List writers/stars for videos belonging to a given studio.",
        description="Print '<count>: <writer>' for every writer appearing on videos of the given studio.",
        epilog="Example:\n  plexadm list studio-writers 'Brazzers'",
    )
    studio_writers.add_argument(
        "studio",
        metavar="STUDIO",
        help="Exact studio name to filter on.",
    )
    set_func(studio_writers, list_studio_writers)

    renames = _make_sub(
        list_sub,
        "renames",
        help="Report file renames needed so on-disk filenames match Plex titles.",
        description=(
            "For each video whose filename does not match its Plex title, print a\n"
            "human-readable diff. Videos with multiple file locations are flagged with\n"
            "a WARNING instead, since it's ambiguous which one to rename.\n"
            "\n"
            "To generate a `mv` script from the same underlying data, use\n"
            "`plexadm tools rename-gen-script` instead."
        ),
        epilog=("Examples:\n  plexadm list renames\n  plexadm list renames 'Brazzers'"),
    )
    renames.add_argument(
        "filter_text",
        nargs="?",
        metavar="FILTER",
        help="Only include videos whose title or file path contains this substring.",
    )
    renames.add_argument(
        "--base-dir",
        default=SCENE_BASE_DIR,
        metavar="DIR",
        help=f"Base directory prefix to strip from file paths (default: {SCENE_BASE_DIR}).",
    )
    set_func(renames, list_renames)

    special_help = {
        "uncategorized": "alias of no-composition",
        "uncollected": "videos that are not in any collection at all",
        "merged": "videos with more than one external GUID (likely merged)",
        "potential-indie": "non-scene videos with no studio whose title contains ' - '",
        "multi-f-without-category": "videos with multiple title-derived writers but no composition collection",
        "no-composition": "videos missing every composition category (FFM, MMF, ...)",
        "no-hair": "videos missing every hair-colour collection",
        "duplicates": "videos Plex flags as duplicate=true (multiple file versions on one item)",
    }
    special = _make_sub(
        list_sub,
        "special",
        help="Run one of the built-in special-case audits over the library.",
        description=(
            "Audit the library for a specific class of metadata gap. Pick one KIND:\n\n"
            + "\n".join(f"  {kind:<28}{desc}" for kind, desc in special_help.items())
        ),
        epilog=(
            "Examples:\n"
            "  plexadm list special uncategorized\n"
            "  plexadm list special no-hair\n"
            "  plexadm list special uncollected\n"
            "  plexadm list special duplicates\n"
            "\n"
            "For a full markdown report with delete recommendations instead, use\n"
            "`plexadm tools dupes-report`."
        ),
    )
    special.add_argument(
        "kind",
        choices=list(special_help),
        metavar="KIND",
        help="Which audit to run (see description for the list).",
    )
    special.add_argument(
        "--base-dir",
        default=DEFAULT_DUPES_BASE_DIR,
        metavar="DIR",
        help=(
            "Replacement for Plex's internal '/data/' path prefix (default: "
            f"{DEFAULT_DUPES_BASE_DIR}). Only used by the 'duplicates' kind."
        ),
    )
    set_func(special, list_special)


def _build_collection_commands(sub: Any) -> None:
    collection = _make_sub(
        sub,
        "collection",
        help="Mutate a manual collection (add/remove videos, copy, sync helpers).",
        description=(
            "Commands that mutate manual collections. Membership changes are written\nto the Plex server immediately."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm collection add-title '01: Composition: Solo' 'masturbation' --skip-scenes\n"
            "  plexadm collection add-search '01: Prop: Oil' 'Oily'\n"
            "  plexadm collection copy 'Old Name' 'New Name'\n"
            "  plexadm collection sync-unrated"
        ),
    )
    collection_sub = _add_subparsers(collection, dest="collection_command", title="collection subcommands")

    add_title = _make_sub(
        collection_sub,
        "add-title",
        help="Add videos whose title matches PATTERN to COLLECTION.",
        description=(
            "Walk every video and add the ones whose title contains PATTERN\n"
            "(case-insensitive substring match) to COLLECTION."
        ),
        epilog="Example:\n  plexadm collection add-title '01: Prop: Oil' 'oily' --skip-scenes",
    )
    add_title.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_title.add_argument("pattern", metavar="PATTERN", help="Substring to match in the video title.")
    add_title.add_argument(
        "--startswith",
        action="store_true",
        help="Require the title to START with PATTERN rather than contain it.",
    )
    add_title.add_argument(
        "--skip-scenes",
        action="store_true",
        help="Skip videos whose title contains ' (Scene #' (typically multi-scene rips).",
    )
    set_func(add_title, add_matching_titles)

    add_search = _make_sub(
        collection_sub,
        "add-search",
        help="Add videos to COLLECTION via one or more Plex server-side title searches.",
        description=(
            "Use Plex's server-side title search for one or more PATTERN values and add videos matching any of them\n"
            "that are not already in COLLECTION. Multiple patterns are OR-combined in one Plex search request.\n"
            "Faster than repeated `add-title` or `add-search` calls for big libraries, but matches per Plex's\n"
            "search semantics, not a pure substring."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm collection add-search '01: Prop: Fuck Machine' 'fuck machine' 'fuckmachine'\n"
            "  plexadm collection add-search '01: Activity: Anal' 'Anal' 'sodomy' 'sodomiz'"
        ),
    )
    add_search.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_search.add_argument(
        "pattern", metavar="PATTERN", nargs="+", help="One or more texts passed to Plex title search."
    )
    add_search.add_argument(
        "--exclude-collection",
        action="append",
        metavar="COLLECTION",
        help="Skip matches already in COLLECTION (repeatable). Use for keyword matches that "
        "would otherwise conflict with an existing, more reliable tag - e.g. a title-text match "
        "for Solo should not override a video already tagged '01: Composition: MF Only'.",
    )
    add_search.add_argument(
        "--exclude-collection-prefix",
        action="append",
        metavar="PREFIX",
        help="Skip matches already in any collection whose title starts with PREFIX (repeatable, "
        "checked client-side). Use to exclude a whole family at once - e.g. "
        "--exclude-collection-prefix '01: Composition:' for Solo, instead of listing every "
        "individual composition collection with --exclude-collection.",
    )
    set_func(add_search, add_search_results)

    add_writer = _make_sub(
        collection_sub,
        "add-writer",
        help="Add videos with an exact writer match to COLLECTION.",
        description=(
            "Walk every video and add the ones whose writer list contains an exact\n"
            "(case-insensitive) match for PATTERN to COLLECTION."
        ),
        epilog="Example:\n  plexadm collection add-writer '01: Activity: Extreme Throating' 'Tiptobase69'",
    )
    add_writer.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_writer.add_argument("pattern", metavar="WRITER", help="Exact writer name to match (case-insensitive).")
    set_func(add_writer, add_writer_matches)

    add_writers = _make_sub(
        collection_sub,
        "add-writers",
        help="Add videos for every writer listed in FILE to COLLECTION.",
        description=(
            "Read writer names from FILE (one per line) and add every video matching\n"
            "any of those writers to COLLECTION. Videos already in the LOCKED\n"
            "collection are skipped."
        ),
        epilog="Example:\n  plexadm collection add-writers '01: Hair: Blonde' /usr/local/share/plexadm/reference/writers_blonde.txt",
    )
    add_writers.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_writers.add_argument("file", metavar="FILE", help="Path to a writer-list file (one name per line).")
    add_writers.add_argument(
        "--single-writer-only",
        action="store_true",
        help="Skip videos with more than one credited writer (e.g. for Solo, where a listed "
        "performer co-starring in a multi-writer scene should not tag that scene Solo).",
    )
    set_func(add_writers, add_writers_file)

    add_solo_parser = _make_sub(
        collection_sub,
        "add-solo",
        help="Add listed solo writers only when exactly one writer is credited and no other composition or "
        "Lesbian is set.",
        description=(
            "Read writer names from FILE and add matching videos to '01: Composition: Solo' only when the video has\n"
            "exactly one credited writer, no other '01: Composition:' collection membership, and no\n"
            f"'{LESBIAN_COLLECTION}' membership."
        ),
        epilog="Example:\n  plexadm collection add-solo /usr/local/share/plexadm/reference/writers_solo.txt",
    )
    add_solo_parser.add_argument("file", metavar="FILE", help="Path to a writer-list file (one name per line).")
    set_func(add_solo_parser, add_solo)

    add_exclusive = _make_sub(
        collection_sub,
        "add-exclusive-writers",
        help="Add videos whose two or more writers are all listed in FILE to COLLECTION. Never removes.",
        description=(
            "Read writer names from FILE (one per line) and add every video that credits two or more writers,\n"
            "all of them listed, to COLLECTION, creating it if needed. Nothing is ever removed, so videos added\n"
            "by hand stay. Videos in the LOCKED collection are skipped, and COLLECTION must not be smart.\n"
            "Run it after anything that tags hair colors when using --hair-color."
        ),
        epilog=(
            "Example:\n  plexadm collection add-exclusive-writers '01: Theme: Redhead Exclusive' "
            "/usr/local/share/plexadm/reference/writers_redhead.txt --hair-color Red"
        ),
    )
    add_exclusive.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_exclusive.add_argument("file", metavar="FILE", help="Path to a writer-list file (one name per line).")
    add_exclusive.add_argument(
        "--hair-color",
        metavar="COLOR",
        help="Also skip videos tagged with any '01: Hair:' collection other than '01: Hair: COLOR'.",
    )
    set_func(add_exclusive, add_exclusive_writers)

    copy = _make_sub(
        collection_sub,
        "copy",
        help="Copy all videos from SOURCE collection into TARGET collection.",
        description="Add every video in SOURCE to TARGET. SOURCE is left unchanged.",
        epilog="Example:\n  plexadm collection copy 'Old Smart Collection' 'New Manual Collection'",
    )
    copy.add_argument("source", metavar="SOURCE", help="Collection to read from.")
    copy.add_argument("target", metavar="TARGET", help="Collection to write to.")
    set_func(copy, copy_collection)

    copy_studio_parser = _make_sub(
        collection_sub,
        "copy-studio",
        help="Add every video with the given studio to COLLECTION.",
        description="Find videos whose studio equals STUDIO and add any missing ones to COLLECTION.",
        epilog="Example:\n  plexadm collection copy-studio 'Brazzers' '02: Studio: Brazzers'",
    )
    copy_studio_parser.add_argument("studio", metavar="STUDIO", help="Studio name to filter by.")
    copy_studio_parser.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    set_func(copy_studio_parser, copy_studio)

    headcount_parser = _make_sub(
        collection_sub,
        "add-studio-headcount",
        help="Tag a studio's compositions from the number of credited writers.",
        description=(
            "For a studio whose writers are the women only, with one man in every scene: 2 writers is FFM; 3 is "
            "FFFM, Reverse Gangbang and Orgy; 4 or more is Reverse Gangbang and Orgy. Only adds. Fails, after "
            "tagging the others, if any video credits fewer than 2 writers."
        ),
        epilog="Example:\n  plexadm collection add-studio-headcount 'Angels Love'",
    )
    headcount_parser.add_argument("studio", metavar="STUDIO", help="Studio name to filter by.")
    set_func(headcount_parser, add_studio_headcount)

    remove_title = _make_sub(
        collection_sub,
        "remove-title",
        help="Remove videos whose title matches PATTERN from COLLECTION.",
        description="Walk COLLECTION and remove every video whose title contains PATTERN (case-insensitive).",
        epilog="Example:\n  plexadm collection remove-title '01: Composition: Solo' 'duo'",
    )
    remove_title.add_argument("collection", metavar="COLLECTION", help="Collection to remove from.")
    remove_title.add_argument("pattern", metavar="PATTERN", help="Substring to match in the video title.")
    set_func(remove_title, remove_matching_titles)

    add_duration = _make_sub(
        collection_sub,
        "add-duration",
        help="Add every video matching a duration bound (and optional ad hoc filters) to COLLECTION.",
        description=(
            "Add every video whose duration is below --max-duration-ms and/or above\n"
            "--min-duration-ms to COLLECTION. If neither bound is given, defaults to\n"
            f"--max-duration-ms {DEFAULT_SHORT_VIDEO_MAX_DURATION_MS} (short videos), matching this\n"
            "command's old name/behavior as 'add-short'.\n\n"
            "--filters takes a JSON object of additional Plex advanced-search conditions,\n"
            "AND-combined with the duration bound(s) - the same dict shape accepted by\n"
            '`LibrarySection.search(filters=...)` (e.g. \'{"studio": "Independent Content", '
            '"collection!": "01: Theme: Live Stream"}\').'
        ),
        epilog=(
            "Examples:\n"
            "  plexadm collection add-duration '01: Duration: Short' --max-duration-ms 60000\n"
            "  plexadm collection add-duration '77: Misc Review: Indie Long No Livestream' "
            "--min-duration-ms 3600000 "
            '--filters \'{"studio": "Independent Content", "collection!": "01: Theme: Live Stream"}\''
        ),
    )
    add_duration.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_duration.add_argument(
        "--max-duration-ms",
        type=int,
        default=None,
        metavar="MS",
        help=f"Maximum video duration in milliseconds (default: {DEFAULT_SHORT_VIDEO_MAX_DURATION_MS} if "
        "--min-duration-ms is also omitted; otherwise unbounded).",
    )
    add_duration.add_argument(
        "--min-duration-ms",
        type=int,
        default=None,
        metavar="MS",
        help="Minimum video duration in milliseconds (default: unbounded).",
    )
    add_duration.add_argument(
        "--filters",
        metavar="JSON",
        help="Extra Plex advanced-search filters as a JSON object, AND-combined with the duration bound(s).",
    )
    set_func(add_duration, add_duration_collection)

    add_orgy = _make_sub(
        collection_sub,
        "add-orgy",
        help="Add videos with 4+ writers to COLLECTION.",
        description="Add every video with at least --min-writers writers to COLLECTION.",
        epilog="Example:\n  plexadm collection add-orgy '01: Composition: Orgy'",
    )
    add_orgy.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    add_orgy.add_argument(
        "--min-writers",
        type=int,
        default=4,
        metavar="N",
        help="Minimum number of writers to qualify (default: 4).",
    )
    set_func(add_orgy, add_orgy_collection)

    add_vertical = _make_sub(
        collection_sub,
        "add-vertical",
        help="Add every vertically-oriented video to COLLECTION.",
        description="Add every video whose first media is taller than it is wide (height > width) to COLLECTION.",
        epilog="Example:\n  plexadm collection add-vertical '01: Category: Vertical Video'",
    )
    add_vertical.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    set_func(add_vertical, add_vertical_collection)

    sync_unrated_parser = _make_sub(
        collection_sub,
        "sync-unrated",
        help=f"Keep COLLECTION in sync with the set of unrated videos (default: '{UNRATED_COLLECTION}').",
        description=(
            "Add every unrated video that is not already in COLLECTION and remove\n"
            f"every rated video that is. Defaults to '{UNRATED_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-unrated",
    )
    sync_unrated_parser.add_argument(
        "collection",
        nargs="?",
        default=UNRATED_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{UNRATED_COLLECTION}').",
    )
    set_func(sync_unrated_parser, sync_unrated)

    sync_no_studio_parser = _make_sub(
        collection_sub,
        "sync-no-studio",
        help=f"Keep COLLECTION in sync with the set of studio-less videos (default: '{NO_STUDIO_COLLECTION}').",
        description=(
            "Add every video with no studio that is missing from COLLECTION and remove\n"
            f"every video that now has a studio assigned. Defaults to '{NO_STUDIO_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-no-studio",
    )
    sync_no_studio_parser.add_argument(
        "collection",
        nargs="?",
        default=NO_STUDIO_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{NO_STUDIO_COLLECTION}').",
    )
    set_func(sync_no_studio_parser, sync_no_studio)

    sync_no_composition_parser = _make_sub(
        collection_sub,
        "sync-no-composition",
        help=f"Keep COLLECTION in sync with videos that have no composition (default: '{NO_COMPOSITION_REVIEW_COLLECTION}').",
        description=(
            "Add videos that belong to no collection whose name starts with '01: Composition:' and are not in "
            f"'{NON_SEXUAL_COLLECTION}'. Remove videos that no longer match. The target is a regular collection "
            f"so smart collections can refine it. Defaults to '{NO_COMPOSITION_REVIEW_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-no-composition",
    )
    sync_no_composition_parser.add_argument(
        "collection",
        nargs="?",
        default=NO_COMPOSITION_REVIEW_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{NO_COMPOSITION_REVIEW_COLLECTION}').",
    )
    set_func(sync_no_composition_parser, sync_no_composition)

    sync_single_writer_parser = _make_sub(
        collection_sub,
        "sync-single-writer-no-composition",
        help=f"Keep COLLECTION in sync with one-writer videos that have no composition "
        f"(default: '{SINGLE_WRITER_COLLECTION}').",
        description=(
            "Add videos that credit exactly one writer, belong to no collection whose name starts with "
            f"'01: Composition:' and are not in '{NON_SEXUAL_COLLECTION}'. Remove videos that no longer match. "
            "COLLECTION is a regular collection, because a smart filter cannot count writers, and a smart "
            "collection of that name is left alone. Videos in the LOCKED collection are never changed."
        ),
        epilog="Example:\n  plexadm collection sync-single-writer-no-composition",
    )
    sync_single_writer_parser.add_argument(
        "collection",
        nargs="?",
        default=SINGLE_WRITER_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{SINGLE_WRITER_COLLECTION}').",
    )
    set_func(sync_single_writer_parser, sync_single_writer_no_composition)

    sync_multi_writer_parser = _make_sub(
        collection_sub,
        "sync-multi-writer-no-composition",
        help=f"Keep COLLECTION in sync with videos of two or more writers that have no composition "
        f"(default: '{MULTI_WRITER_COLLECTION}').",
        description=(
            "Add videos that credit two or more writers, belong to no collection whose name starts with "
            f"'01: Composition:' and are not in '{NON_SEXUAL_COLLECTION}'. Remove videos that no longer match. "
            "COLLECTION is a regular collection, because a smart filter cannot count writers, and a smart "
            "collection of that name is left alone. Videos in the LOCKED collection are never changed."
        ),
        epilog="Example:\n  plexadm collection sync-multi-writer-no-composition",
    )
    sync_multi_writer_parser.add_argument(
        "collection",
        nargs="?",
        default=MULTI_WRITER_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{MULTI_WRITER_COLLECTION}').",
    )
    set_func(sync_multi_writer_parser, sync_multi_writer_no_composition)

    sync_no_hair_color_parser = _make_sub(
        collection_sub,
        "sync-no-hair-color",
        help=f"Keep COLLECTION in sync with videos that have no hair-color collection (default: '{NO_HAIR_COLOR_REVIEW_COLLECTION}').",
        description=(
            "Add videos that belong to no collection whose name starts with '01: Hair:' and are not in "
            f"'{NON_SEXUAL_COLLECTION}'. Remove videos that no longer match. Keep the Indie refinement smart "
            f"collection based on the regular '{NO_HAIR_COLOR_REVIEW_COLLECTION}' collection. Defaults to "
            f"'{NO_HAIR_COLOR_REVIEW_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-no-hair-color",
    )
    sync_no_hair_color_parser.add_argument(
        "collection",
        nargs="?",
        default=NO_HAIR_COLOR_REVIEW_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{NO_HAIR_COLOR_REVIEW_COLLECTION}').",
    )
    set_func(sync_no_hair_color_parser, sync_no_hair_color)

    add_ppv_parser = _make_sub(
        collection_sub,
        "add-ppv",
        help=f"Add videos whose filename matches '{PPV_FILENAME_PATTERN}' to COLLECTION (default: '{PPV_COLLECTION}').",
        description=(
            "Add every video whose filename matches "
            f"'{PPV_FILENAME_PATTERN}' that is missing from COLLECTION. Defaults to '{PPV_COLLECTION}'. Plex has "
            "no native filename filter, so matching happens in Python, not as a Plex search. Add-only: a "
            "filename no longer matching the pattern (e.g. after a manual rename) doesn't mean the video "
            "stopped being valid PPV content, so this never removes existing members."
        ),
        epilog="Example:\n  plexadm collection add-ppv",
    )
    add_ppv_parser.add_argument(
        "collection",
        nargs="?",
        default=PPV_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{PPV_COLLECTION}').",
    )
    set_func(add_ppv_parser, add_ppv)

    lock_titles_parser = _make_sub(
        collection_sub,
        "lock-titles",
        help="Lock title and sort title for every item in COLLECTION to their current values.",
        description=(
            "Lock the title and sort title fields for every item in COLLECTION, so agent\n"
            "refresh/matching can't silently overwrite a manually-picked title (e.g. merged-\n"
            "duplicate items whose title was chosen by hand from among several release names)."
        ),
        epilog="Example:\n  plexadm collection lock-titles '00A: DUPES'",
    )
    lock_titles_parser.add_argument("collection", metavar="COLLECTION", help="Target collection name.")
    set_func(lock_titles_parser, lock_collection_titles)

    rename_categories_parser = _make_sub(
        collection_sub,
        "rename-categories",
        help="Rename existing '01: Category:' collections into the Activity/Composition/"
        "Cumshot/Prop/Theme/Attributes taxonomy.",
        description=(
            "Renames every real '01: Category:' collection per the hand-classified table in\n"
            "plexadm.stash_backfill_tags._EXISTING_CATEGORY_RENAMES (the same table the\n"
            "'plexadm stash unmapped-tags' report's rename-suggestions section is built from).\n"
            "Only renames collections that actually exist today; anything left unclassified\n"
            "(format tags, a likely studio name, etc.) is untouched.\n\n"
            "Composition collections (Solo, MMF, FFM, Lesbian, Orgy, ...) are skipped by\n"
            "default: 'plexadm stash backfill-tags' matches these against Stash tags by exact\n"
            "name, and the Stash side isn't renamed by this command, so renaming them here\n"
            "would silently break that matching. Pass --include-composition once the Stash\n"
            "tags have a matching rename in place.\n\n"
            "Run every other script that references a renamed collection by its old name\n"
            "(set_tags_based_on_title.sh, copy_collections.sh, set_tags_based_on_writers.sh,\n"
            "mass_process.sh) needs to already be updated before running this for real, or\n"
            "they'll start failing to find their target collections."
        ),
        epilog="Example:\n  plexadm collection rename-categories --dry-run",
    )
    rename_categories_parser.add_argument(
        "--include-composition",
        action="store_true",
        help="Also rename composition collections (Solo, MMF, FFM, Lesbian, Orgy, ...) - only "
        "safe once the corresponding Stash tags have been renamed to match.",
    )
    set_func(rename_categories_parser, rename_categories)

    sync_lesbian_single_writer_parser = _make_sub(
        collection_sub,
        "sync-lesbian-single-writer",
        help=(
            f"Flag likely-mistagged '{LESBIAN_COLLECTION}' members in COLLECTION "
            f"(default: '{LESBIAN_SINGLE_WRITER_REVIEW_COLLECTION}')."
        ),
        description=(
            f"Add every '{LESBIAN_COLLECTION}' member with exactly one credited writer to "
            "COLLECTION (any studio, including Independent Content), and remove anything in "
            "COLLECTION that no longer matches (left '01: Activity: Lesbian' or gained a second "
            "writer). This is a review/cataloging collection only - it "
            f"never removes anything from '{LESBIAN_COLLECTION}' itself.\n"
            f"Defaults to '{LESBIAN_SINGLE_WRITER_REVIEW_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-lesbian-single-writer",
    )
    sync_lesbian_single_writer_parser.add_argument(
        "collection",
        nargs="?",
        default=LESBIAN_SINGLE_WRITER_REVIEW_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{LESBIAN_SINGLE_WRITER_REVIEW_COLLECTION}').",
    )
    set_func(sync_lesbian_single_writer_parser, sync_lesbian_single_writer)

    sync_comp_conflicts_parser = _make_sub(
        collection_sub,
        "sync-comp-conflicts",
        help=f"Keep '{ALL_CONFLICTS_COLLECTION}' equal to every video with contradicting compositions.",
        description=(
            f"Add every video in any conflicting pair of collections to '{ALL_CONFLICTS_COLLECTION}' and "
            "remove the ones that no longer conflict. The pairs are defined in plexadm.comp_review."
        ),
        epilog="Example:\n  plexadm collection sync-comp-conflicts",
    )
    set_func(sync_comp_conflicts_parser, sync_comp_conflicts)

    sync_fff_orgy_parser = _make_sub(
        collection_sub,
        "sync-fff-orgy-review",
        help=f"Keep '{FFF_ORGY_REVIEW_COLLECTION}' equal to FFF+ orgies crediting fewer than 4 writers.",
        description=(
            f"Add every video in both FFF+ and Orgy with fewer than 4 writers to '{FFF_ORGY_REVIEW_COLLECTION}', "
            "unless one of the writers is TBD, and remove the ones that no longer match."
        ),
        epilog="Example:\n  plexadm collection sync-fff-orgy-review",
    )
    set_func(sync_fff_orgy_parser, sync_fff_orgy_review)

    create_comp_reviews_parser = _make_sub(
        collection_sub,
        "create-comp-reviews",
        help="Create the missing per-pair '77: Comp Review:' smart collections.",
        description=(
            "Create one smart collection, sorted by title, for each conflicting pair in plexadm.comp_review "
            "that doesn't have one yet. Existing collections are left alone."
        ),
        epilog="Example:\n  plexadm collection create-comp-reviews --dry-run",
    )
    set_func(create_comp_reviews_parser, create_comp_reviews)

    sync_cumshot_absent_parser = _make_sub(
        collection_sub,
        "sync-cumshot-absent",
        help=f"Flag sexual, non-female-only videos with no Cumshot collection in COLLECTION "
        f"(default: '{CUMSHOT_ABSENT_REVIEW_COLLECTION}').",
        description=(
            "Add every video that isn't in any Cumshot collection (Facial, Bukkake, Cum In "
            "Mouth, ...), isn't Solo or Female Only (no male performer present, so no cumshot "
            "to have), and isn't Non-Sexual, to COLLECTION - and remove anything in COLLECTION "
            "that no longer matches. This is a review/cataloging collection only - it never "
            "touches Cumshot collection membership itself.\n\n"
            "FF Only and FFF+ are covered by Female Only, so copy them into it first "
            "(scripts/copy_collections.sh does).\n\n"
            f"Defaults to '{CUMSHOT_ABSENT_REVIEW_COLLECTION}'."
        ),
        epilog="Example:\n  plexadm collection sync-cumshot-absent",
    )
    sync_cumshot_absent_parser.add_argument(
        "collection",
        nargs="?",
        default=CUMSHOT_ABSENT_REVIEW_COLLECTION,
        metavar="COLLECTION",
        help=f"Target collection name (default: '{CUMSHOT_ABSENT_REVIEW_COLLECTION}').",
    )
    set_func(sync_cumshot_absent_parser, sync_cumshot_absent)


def _build_studio_commands(sub: Any) -> None:
    studio = _make_sub(
        sub,
        "studio",
        help="Mutate the studio field on videos.",
        description="Commands that set or rename the studio metadata on videos.",
        epilog=(
            "Examples:\n"
            "  plexadm studio set-title 'New Sensations' 'new sensations'\n"
            "  plexadm studio set-independent 'Alice'\n"
            "  plexadm studio rename 'Old Studio' 'New Studio'"
        ),
    )
    studio_sub = _add_subparsers(studio, dest="studio_command", title="studio subcommands")

    set_title = _make_sub(
        studio_sub,
        "set-title",
        help="Set the studio on every video whose title matches PATTERN.",
        description=(
            "For every video whose title contains PATTERN (case-insensitive), set the\n"
            "studio to STUDIO unless one is already set. Locks the studio label.\n"
            "Skips videos with a different studio already assigned."
        ),
        epilog="Example:\n  plexadm studio set-title 'New Sensations' 'new sensations' --skip-scenes",
    )
    set_title.add_argument("studio", metavar="STUDIO", help="Studio name to assign.")
    set_title.add_argument("pattern", metavar="PATTERN", help="Title substring to match (case-insensitive).")
    set_title.add_argument(
        "--require-writer",
        action="store_true",
        help="Additionally require that PATTERN appears as an exact writer on the video.",
    )
    set_title.add_argument(
        "--skip-scenes",
        action="store_true",
        help="Skip videos whose title contains ' (Scene #'.",
    )
    set_func(set_title, set_studio_for_title_matches)

    set_independent = _make_sub(
        studio_sub,
        "set-independent",
        help=f"Mark videos as '{INDEPENDENT_STUDIO}' when title matches PATTERN and the writer is exact.",
        description=(
            f"Shortcut for `studio set-title '{INDEPENDENT_STUDIO}' PATTERN --require-writer --skip-scenes`.\n"
            "Used to bulk-tag indie content where the writer name appears in the title."
        ),
        epilog="Example:\n  plexadm studio set-independent 'Alice'",
    )
    set_independent.add_argument(
        "pattern",
        metavar="PATTERN",
        help="Writer/title substring to match (case-insensitive).",
    )
    set_independent.set_defaults(studio=INDEPENDENT_STUDIO, require_writer=True, skip_scenes=True)
    set_func(set_independent, set_studio_for_title_matches)

    bulk_independent = _make_sub(
        studio_sub,
        "bulk-independent",
        help="Mark videos as Independent based on a writer-list file.",
        description=(
            "Read writer names from FILE (one per line). For every studio-less video\n"
            f"whose title contains one of those writers AND who is an exact writer on\n"
            f"the video, set the studio to '{INDEPENDENT_STUDIO}' (skipping scenes)."
        ),
        epilog="Example:\n  plexadm studio bulk-independent /usr/local/share/plexadm/reference/independent_writers.txt",
    )
    bulk_independent.add_argument("file", metavar="FILE", help="Path to writer-list file (one name per line).")
    set_func(bulk_independent, set_independent_for_writers_file)

    rename_studio_parser = _make_sub(
        studio_sub,
        "rename",
        help="Rename a studio across every video that has it.",
        description="Find every video whose studio equals OLD and update it to NEW. Locks the label after editing.",
        epilog="Example:\n  plexadm studio rename 'Old Studio' 'New Studio'",
    )
    rename_studio_parser.add_argument("old", metavar="OLD", help="Existing studio name.")
    rename_studio_parser.add_argument("new", metavar="NEW", help="Replacement studio name.")
    set_func(rename_studio_parser, rename_studio)


def _build_writers_commands(sub: Any) -> None:
    writers_parser = _make_sub(
        sub,
        "writers",
        help="Mutate the writer field on videos based on their titles.",
        description=(
            "Commands that derive writers from video titles using the project's\n"
            "title-parsing rules (comma- and dash-separated names)."
        ),
        epilog=(
            "Examples:\n  plexadm writers set-from-titles\n  plexadm writers set-and-sync\n"
            "  plexadm writers rename Unknown TBD"
        ),
    )
    writers_sub = _add_subparsers(writers_parser, dest="writers_command", title="writers subcommands")

    set_from_titles = _make_sub(
        writers_sub,
        "set-from-titles",
        help="Add writers parsed from each video's title to that video.",
        description=(
            "For every video, parse writer names out of the title (e.g.\n"
            "'Alice, Bob - Foo') and add any that are missing from the writer list."
        ),
        epilog="Example:\n  plexadm writers set-from-titles",
    )
    set_func(set_from_titles, set_writers_from_titles)

    set_and_sync = _make_sub(
        writers_sub,
        "set-and-sync",
        help="Set writers, normalize studio casing, then sync smart collections.",
        description=(
            "Convenience for the common end-of-import flow: derive writers from\n"
            "titles, normalize case-only studio variants using existing smart\n"
            "collection filters, then create missing studio/writer collections."
        ),
        epilog="Example:\n  plexadm writers set-and-sync",
    )
    set_func(set_and_sync, set_writers_and_sync)

    rename_writer_parser = _make_sub(
        writers_sub,
        "rename",
        help="Rename a writer across every video that has it.",
        description=(
            "Find every video with an exact writer match on OLD and replace it with NEW: "
            "in the writer segment of the title, the sort title, and the writer list. "
            "Locks both title fields after editing. 'Unknown' is rejected as a "
            "destination name - use 'TBD' instead."
        ),
        epilog="Example:\n  plexadm writers rename Unknown TBD",
    )
    rename_writer_parser.add_argument("old", metavar="OLD", help="Existing writer name.")
    rename_writer_parser.add_argument("new", metavar="NEW", help="Replacement writer name.")
    set_func(rename_writer_parser, rename_writer)


def _build_smart_collection_commands(sub: Any) -> None:
    smart = _make_sub(
        sub,
        "smart-collections",
        help="Manage auto-generated smart collections for studios and writers.",
        description="Create or rename the smart collections that mirror the studio/writer taxonomy.",
        epilog=(
            "Examples:\n  plexadm smart-collections sync\n  plexadm smart-collections rename '^02: Studio: ' '02: '"
        ),
    )
    smart_sub = _add_subparsers(smart, dest="smart_command", title="smart-collections subcommands")

    sync = _make_sub(
        smart_sub,
        "sync",
        help="Normalize studio casing and create missing studio/writer smart collections.",
        description=(
            "Scan every video, normalize case-only studio variants to the spelling\n"
            "in an existing generated smart collection's filter, and create any\n"
            "missing smart collection of the form\n"
            f"'02: Studio: <studio>' (or '02: {INDEPENDENT_STUDIO}' for indie) and\n"
            "'03: Star: <writer>'. Existing collections are left alone."
        ),
        epilog="Example:\n  plexadm smart-collections sync",
    )
    set_func(sync, sync_smart_collections)

    clone = _make_sub(
        smart_sub,
        "clone",
        help="Clone a smart collection under a new name, AND-combined with an extra filter.",
        description=(
            "Read SOURCE's existing smart-filter tree and create TARGET as a new smart\n"
            "collection with the same conditions plus --add-filter AND-combined in.\n"
            "SOURCE must be a smart collection; TARGET must not already exist."
        ),
        epilog=(
            "Example:\n"
            "  plexadm smart-collections clone '77: Misc Review: No Hair Color' "
            "'77: Misc Review: No Hair Color (Indie)' --add-filter '{\"studio\": \"Independent\"}'"
        ),
    )
    clone.add_argument("source", metavar="SOURCE", help="Existing smart collection to clone from.")
    clone.add_argument("target", metavar="TARGET", help="New smart collection name to create.")
    clone.add_argument(
        "--add-filter",
        required=True,
        metavar="JSON",
        help="Extra Plex advanced-search filter as a JSON object, AND-combined with SOURCE's filters.",
    )
    set_func(clone, clone_smart_collection)

    rename_collection_parser = _make_sub(
        smart_sub,
        "rename",
        help="Bulk-rename collections using a regex substitution.",
        description=(
            "For every collection whose title matches the Python regex PATTERN,\n"
            "rename it by applying re.sub(PATTERN, REPLACEMENT, title). Both smart\n"
            "and manual collections are affected."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm smart-collections rename '^02: Studio: ' '02: '\n"
            "  plexadm smart-collections rename '01: Hair:' '01: Hair Color:'"
        ),
    )
    rename_collection_parser.add_argument("pattern", metavar="PATTERN", help="Python regex to match.")
    rename_collection_parser.add_argument(
        "replacement",
        metavar="REPLACEMENT",
        help="Replacement string passed to re.sub (supports backrefs like \\1).",
    )
    set_func(rename_collection_parser, rename_collections)

    retarget_ppv_parser = _make_sub(
        smart_sub,
        "retarget-ppv",
        help="Retire a writer-specific PPV collection in favor of a shared PPV collection.",
        description=(
            "Move every video in --old-collection into --new-collection (skipping ones\n"
            "already there, then removing them all from --old-collection). Then find\n"
            "every smart collection whose title contains --name-contains and whose filter\n"
            "is exactly 'collection = OLD', and repoint it at\n"
            "'collection = NEW AND writer = WRITER'. Smart collections that reference\n"
            "OLD alongside other conditions are left alone and reported for manual review."
        ),
        epilog=(
            "Example:\n"
            "  plexadm smart-collections retarget-ppv --writer 'WRITER NAME' "
            f"--old-collection 'WRITER PPV COLLECTION' --new-collection '{PPV_COLLECTION}' --name-contains 'WRITER'"
        ),
    )
    retarget_ppv_parser.add_argument(
        "--writer", required=True, metavar="WRITER", help="Writer name to combine with NEW in the retargeted filter."
    )
    retarget_ppv_parser.add_argument(
        "--old-collection", required=True, metavar="OLD", help="Writer-specific PPV collection to retire."
    )
    retarget_ppv_parser.add_argument(
        "--new-collection", required=True, metavar="NEW", help="Shared PPV collection to move videos into."
    )
    retarget_ppv_parser.add_argument(
        "--name-contains",
        required=True,
        metavar="TEXT",
        help="Only retarget smart collections whose title contains this text (case-insensitive).",
    )
    set_func(retarget_ppv_parser, retarget_writer_ppv)


def _build_fixnames_commands(sub: Any) -> None:
    fixnames = _make_sub(
        sub,
        "fixnames",
        help="Rename downloaded videos into the library's standard filename format.",
        description=(
            "Rename one downloaded video in place using a known source naming scheme.\n"
            "Use `auto` when the source scheme is not already known."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm fixnames dlscenes 'Scene 3 From Example - 1080p.mp4' --prefix 'WRITER NAME'\n"
            "  plexadm fixnames wowgirls 'WriterOne_ExampleTitle_1920x1080_30fps.mp4'\n"
            "  plexadm fixnames ultralove 'example-title_writer-one_1920x1080.mp4'\n"
            "  plexadm fixnames auto FILENAME"
        ),
    )
    fixnames_sub = _add_subparsers(fixnames, dest="fixnames_command", title="fixnames subcommands")

    dlscenes = _make_sub(
        fixnames_sub,
        "dlscenes",
        help="Rename a Gamelink/Adult Empire `Scene N From ...` download.",
        description=(
            "Remove source resolution markers, normalize volume numbers, and append\n"
            "the source scene number before renaming FILENAME in place."
        ),
    )
    dlscenes.add_argument("filename", metavar="FILENAME", help="Downloaded video to rename in place.")
    dlscenes.add_argument(
        "--prefix",
        metavar="PREFIX",
        help="Writer/studio prefix for the new filename (default: 'TBD').",
    )
    dlscenes.set_defaults(func=fix_dlscenes_name)

    wowgirls = _make_sub(
        fixnames_sub,
        "wowgirls",
        help="Rename a Wow Girls camel-case download.",
        description="Split camel-case performer/title segments and rename FILENAME in place.",
    )
    wowgirls.add_argument("filename", metavar="FILENAME", help="Downloaded video to rename in place.")
    wowgirls.set_defaults(func=fix_wowgirls_name)

    ultralove = _make_sub(
        fixnames_sub,
        "ultralove",
        help="Rename an Ultrafilms or .love-site download.",
        description="Split dash-separated title/performer segments and rename FILENAME in place.",
    )
    ultralove.add_argument("filename", metavar="FILENAME", help="Downloaded video to rename in place.")
    ultralove.set_defaults(func=fix_ultralove_name)

    auto = _make_sub(
        fixnames_sub,
        "auto",
        help="Detect the source naming scheme and apply its rename.",
        description=(
            "Detect dlscenes, wowgirls, or ultralove from FILENAME and rename it in\n"
            "place. Files already resembling the target format are left unchanged."
        ),
    )
    auto.add_argument("filename", metavar="FILENAME", help="Downloaded video to detect and rename in place.")
    auto.add_argument(
        "--prefix",
        metavar="PREFIX",
        help="Writer/studio prefix when auto detects dlscenes (default: 'TBD').",
    )
    auto.set_defaults(func=fix_name_auto)


def _build_tools_commands(sub: Any) -> None:
    tools = _make_sub(
        sub,
        "tools",
        help="Miscellaneous file-system helpers (renaming, missing-file lookups, uploads).",
        description="One-off helpers that operate on files on disk rather than on Plex metadata.",
        epilog=(
            "Examples:\n"
            "  plexadm tools find-missing-file '/data/NSFW Scenes/Alice/foo.mp4'\n"
            "  plexadm tools rename-gen-script > rename.sh\n"
            "  plexadm tools upload-vids --remote-host truenas\n"
            "  plexadm tools dupes-report"
        ),
    )
    tools_sub = _add_subparsers(tools, dest="tools_command", title="tools subcommands")

    missing = _make_sub(
        tools_sub,
        "find-missing-file",
        help="Find the Plex item that owns a given on-disk file.",
        description="Walk every video and print the title of any whose locations contain PATH. Exits non-zero if none match.",
        epilog="Example:\n  plexadm tools find-missing-file '/data/NSFW Scenes/Alice/foo.mp4'",
    )
    missing.add_argument("path", metavar="PATH", help="Absolute on-disk path to look up.")
    set_func(missing, find_missing_file)

    rename_script = _make_sub(
        tools_sub,
        "rename-gen-script",
        help="Generate `mv` commands for videos whose filename doesn't match their Plex title.",
        description=(
            "For each video whose filename does not match its Plex title, print an `mv`\n"
            "command that renames it into place. Videos with multiple file locations are\n"
            "skipped, since it's ambiguous which one to rename.\n"
            "\n"
            "For a human-readable report of the same mismatches instead, use\n"
            "`plexadm list renames`."
        ),
        epilog="Example:\n  plexadm tools rename-gen-script > rename.sh",
    )
    rename_script.add_argument(
        "filter_text",
        nargs="?",
        metavar="FILTER",
        help="Only include videos whose title or file path contains this substring.",
    )
    rename_script.add_argument(
        "--base-dir",
        default=SCENE_BASE_DIR,
        metavar="DIR",
        help=f"Base directory prefix to strip from file paths (default: {SCENE_BASE_DIR}).",
    )
    set_func(rename_script, rename_gen_script)

    ofdl_names = _make_sub(
        tools_sub,
        "ofdl-gen-names",
        help="Dump the indie-username-to-writer-name mapping from a JSON file.",
        description="Read the mapping JSON file and print `<source>: <target>` lines sorted by source.",
        epilog="Example:\n  plexadm tools ofdl-gen-names --map-file indie_usernames_to_map.json",
    )
    ofdl_names.add_argument(
        "--map-file",
        default="indie_usernames_to_map.json",
        metavar="FILE",
        help="Path to the mapping JSON file (default: indie_usernames_to_map.json).",
    )
    ofdl_names.set_defaults(func=gen_ofdl_names)

    rsync = _make_sub(
        tools_sub,
        "ofdl-rsync",
        help="Run `rsync -avh --progress SOURCE DESTINATION` and return its exit code.",
        description="Thin wrapper that prints the rsync command then executes it.",
        epilog="Example:\n  plexadm tools ofdl-rsync ./downloads/ truenas:/mnt/data/incoming/",
    )
    rsync.add_argument("source", metavar="SOURCE", help="rsync source path.")
    rsync.add_argument("destination", metavar="DESTINATION", help="rsync destination path.")
    rsync.set_defaults(func=ofdl_rsync)

    fps = _make_sub(
        tools_sub,
        "remove-fps-title",
        help="Rename FILENAME on disk to strip embedded fps suffixes (_24fps, _30fps, ...).",
        description=(
            "Rename FILENAME, removing any `_{24,25,30,35,40,45,50,60,65,...}fps` suffix\n"
            "in the basename. The rename uses shutil.move; the file is modified in place."
        ),
        epilog="Example:\n  plexadm tools remove-fps-title 'scene_60fps.mp4'",
    )
    fps.add_argument("filename", metavar="FILENAME", help="File to rename.")
    fps.set_defaults(func=remove_fps_title)

    upload = _make_sub(
        tools_sub,
        "upload-vids",
        help="scp every *.mp4 in the cwd to the configured Plex host, then delete locally.",
        description=(
            "For every *.mp4 in the current directory, derive the star/writer name from\n"
            "the filename (first segment before ',' or '-'), ensure the destination\n"
            "directory exists on the remote host, scp the file as `<name>.tmp`, then\n"
            "rename it into place and delete the local copy."
        ),
        epilog="Example:\n  plexadm tools upload-vids --remote-host truenas",
    )
    upload.add_argument(
        "--remote-host",
        default="truenas",
        metavar="HOST",
        help="SSH host to upload to (default: truenas).",
    )
    upload.add_argument(
        "--upload-path",
        default="/mnt/myzmirror/plexdata/NSFW Scenes",
        metavar="PATH",
        help="Remote base directory under which '<star>/<file>' will be placed (default: /mnt/myzmirror/plexdata/NSFW Scenes).",
    )
    upload.set_defaults(func=upload_vids)

    dupes = _make_sub(
        tools_sub,
        "dupes-report",
        help="Generate a markdown report of Plex duplicate=true videos with delete recommendations.",
        description=(
            "Search for every video Plex flags duplicate=true (multiple file versions\n"
            "attached to one item) and write a markdown report listing each file's full\n"
            "path, duration, size, and resolution, plus whether the item's title and sort\n"
            "title are locked fields.\n"
            "\n"
            "Each group gets a recommendation, never an automatic deletion:\n"
            "  - durations don't match (>1s apart)   -> needs manual review\n"
            "  - durations match, a PPV file is the highest resolution\n"
            "                                        -> delete the non-PPV file(s)\n"
            "  - durations match, no PPV file present -> delete the lowest-resolution/size\n"
            "                                             file(s)\n"
            "  - durations match, a PPV file exists but isn't the highest resolution\n"
            "                                        -> needs manual review"
        ),
        epilog=(
            "Examples:\n"
            "  plexadm tools dupes-report\n"
            "  plexadm tools dupes-report --output reference/dupes_report.md\n"
            "  plexadm tools dupes-report --base-dir /other/mount/plexdata/"
        ),
    )
    dupes.add_argument(
        "--output",
        default="reference/dupes_report.md",
        metavar="PATH",
        help="Markdown report output path (default: reference/dupes_report.md).",
    )
    dupes.add_argument(
        "--base-dir",
        default=DEFAULT_DUPES_BASE_DIR,
        metavar="DIR",
        help=f"Replacement for Plex's internal '/data/' path prefix (default: {DEFAULT_DUPES_BASE_DIR}).",
    )
    set_func(dupes, tools_dupes_report)


def _build_top_command(sub: Any) -> None:
    top_help = {
        "categories": "count of videos per '01: Category:' collection, ranked low to high",
        "studios": "most common studios, ranked high to low",
        "writers-without-studios": "most common writer names among studio-less videos",
        "scenes-without-studios": "most common writer names among studio-less SCENES",
        "unrated-writers": f"most common writer names inside '{UNRATED_COLLECTION}'",
        "unrated-scenes": f"most common writer names inside '{UNRATED_COLLECTION}' for SCENES",
    }
    top = _make_sub(
        sub,
        "top",
        help="Print the top N items for one of the built-in rankings.",
        description=(
            "Rank library content by one of these SOURCES:\n\n"
            + "\n".join(f"  {key:<28}{desc}" for key, desc in top_help.items())
            + "\n\nUse --limit to control how many rows are printed. `scenes-without-studios`"
            "\nand `unrated-scenes` imply --scenes."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm top categories --limit 25\n"
            "  plexadm top studios\n"
            "  plexadm top unrated-writers --limit 50"
        ),
    )
    top.add_argument(
        "source",
        choices=list(top_help),
        metavar="SOURCE",
        help="Ranking to print (see description for the list).",
    )
    top.add_argument(
        "--limit",
        type=int,
        default=15,
        metavar="N",
        help="Maximum number of rows to print (default: 15).",
    )
    top.add_argument(
        "--collection",
        metavar="NAME",
        help="Override the collection used for writer-name rankings.",
    )
    top.add_argument(
        "--scenes",
        action="store_true",
        help="Only count rows whose title contains 'Scene #' (implied by *-scenes sources).",
    )
    set_func(top, print_top)


def _build_stash_commands(sub: Any) -> None:
    from plexadm.stash_backfill_tags import (
        apply_review as stash_apply_review,
    )
    from plexadm.stash_backfill_tags import (
        backfill_tags as stash_backfill_tags,
    )
    from plexadm.stash_backfill_tags import (
        rename_tags as stash_rename_tags,
    )
    from plexadm.stash_backfill_tags import (
        unmapped_tags as stash_unmapped_tags,
    )

    stash_parser = _make_sub(
        sub,
        "stash",
        help="Commands that sync Plex metadata into a Stash library.",
        description=(
            "Commands that read from Plex and write metadata into a Stash instance.\n"
            "The Stash endpoint is read from the config file (stashEndpoint key)\n"
            "or overridden with --stash-endpoint."
        ),
        epilog="Example:\n  plexadm stash reconcile --limit 25",
    )
    stash_sub = _add_subparsers(stash_parser, dest="stash_command", title="stash subcommands")

    reconcile_parser = _make_sub(
        stash_sub,
        "reconcile",
        help="Backfill Stash scenes with Plex metadata (title, performers, studio, tags, rating).",
        description=(
            "Reads every Plex item in the configured library section, finds the\n"
            "corresponding Stash scene(s) by file path, and writes Plex metadata\n"
            "(title, writers→performers, studio, collections→tags, director,\n"
            "rating, play count) to each matched Stash scene.\n"
            "\n"
            "The Plex ratingKey is stored in the Stash scene custom field\n"
            "plex_rating_key as a decimal string. It is a lookup hint for this Plex\n"
            "server; matching still uses file paths. Find scenes with the Stash\n"
            "custom-field EQUALS filter, passing the key as a string. Reconcile replaces\n"
            "a stale value on a later path match, but does not globally remove keys from\n"
            "scenes without a current Plex match.\n"
            "\n"
            "Keep the Plex library unchanged until reconcile completes. Partial scopes\n"
            "still read the full Plex listing to detect shared paths, adding one\n"
            "library-wide read. Items with missing keys or ambiguous path ownership are\n"
            "skipped. Items without descriptive metadata still receive a key-only update.\n"
            "\n"
            "Only Plex collections prefixed '01: ' are mapped to Stash tags;\n"
            "the prefix is stripped (e.g. '01: Activity: Blowjob' → 'Activity: Blowjob').\n"
            "\n"
            "Outputs a per-scene change log and exports a CSV listing scenes that\n"
            "still need enrichment (matched with no Plex data, or Stash scenes with\n"
            "no Plex match at all).\n"
            "\n"
            "By default, triggers a Stash library scan (with phash generation) first\n"
            "and waits for it to finish, then runs Stash Clean before matching on a\n"
            "full-library reconcile. The scan lets Stash update moved-file paths\n"
            "before Clean removes records for files no longer present. Stash storage\n"
            "must be available. Use --skip-scan if you already scanned Stash yourself;\n"
            "Clean still runs for a full-library reconcile.\n"
            "\n"
            "Writes are applied immediately. Use --limit for a test run against a\n"
            "small subset before pointing this at the full library. Stash Clean is\n"
            "skipped for --limit, --path, and --added-in-last-days runs because it\n"
            "removes stale records across the entire Stash library.\n"
            "\n"
            "--added-in-last-days N filters to Plex items added in the last N days\n"
            "(the item selection is a server-side Plex query) - use this for routine\n"
            "runs that only need to catch up on recently-added content. Reconcile still\n"
            "reads the full Plex listing to detect path collisions. Because it's a\n"
            "partial scan like --limit and --path, the 'Stash scenes with no Plex match'\n"
            "scope is skipped in these modes too."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm stash reconcile --limit 25\n"
            "  plexadm stash reconcile --log-level INFO\n"
            "  plexadm stash reconcile --csv-output scope.csv\n"
            "  plexadm stash reconcile --skip-scan\n"
            "  plexadm stash reconcile --added-in-last-days 7"
        ),
    )
    reconcile_parser.add_argument(
        "--limit",
        metavar="N",
        type=int,
        help="Stop after processing N Plex items (useful for test runs before a full run).",
    )
    reconcile_parser.add_argument(
        "--path",
        metavar="PREFIX",
        help="Only process Plex items whose file path starts with a non-empty PREFIX (e.g. /data/NSFW Scenes/Studio Name).",
    )
    reconcile_parser.add_argument(
        "--added-in-last-days",
        metavar="N",
        type=int,
        dest="added_in_last_days",
        help="Only process Plex items added in the last N days (server-side Plex filter on addedAt, "
        "instead of walking the full library). Combine with --path to further narrow the set.",
    )
    reconcile_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    reconcile_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config (e.g. http://localhost:9999).",
    )
    reconcile_parser.add_argument(
        "--csv-output",
        metavar="PATH",
        default="stash_scope.csv",
        dest="csv_output",
        help="Path for the scope CSV export (default: stash_scope.csv).",
    )
    reconcile_parser.add_argument(
        "--skip-scan",
        action="store_true",
        dest="skip_scan",
        help="Skip the automatic Stash library scan (with phash generation). Stash Clean still "
        "runs for a full-library reconcile; it is skipped for partial scopes.",
    )
    set_func(reconcile_parser, stash_reconcile)

    backfill_parser = _make_sub(
        stash_sub,
        "backfill-tags",
        help="Backfill Plex composition collections from matched Stash scene tags.",
        description=(
            "Reads every Plex item in the configured library section, matches Stash\n"
            "scenes by file path, and immediately adds missing, unambiguous\n"
            "Composition/Hair memberships plus accepted full-taxonomy suggestions to Plex,\n"
            "creating taxonomy collections as needed. Potential removals and internally\n"
            "ambiguous Stash tags are written to a JSON review file and are never removed\n"
            "by this command."
        ),
        epilog=(
            "Examples:\n"
            "  plexadm stash backfill-tags --dry-run --limit 25\n"
            "  plexadm stash backfill-tags --review-output reference/stash_backfill_review.json"
        ),
    )
    backfill_parser.add_argument(
        "--limit",
        metavar="N",
        type=int,
        help="Stop after processing N Plex items (useful for test runs before a full run).",
    )
    backfill_parser.add_argument(
        "--path",
        metavar="PREFIX",
        help="Only process Plex items whose file path starts with PREFIX.",
    )
    backfill_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    backfill_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config.",
    )
    backfill_parser.add_argument(
        "--review-output",
        metavar="PATH",
        default="reference/stash_backfill_review.json",
        dest="review_output",
        help="Path for staged removals and ambiguous entries (default: reference/stash_backfill_review.json).",
    )
    backfill_parser.add_argument(
        "--report-output",
        metavar="PATH",
        default="reference/stash_backfill_report.md",
        dest="report_output",
        help="Markdown run report path (default: reference/stash_backfill_report.md).",
    )
    set_func(backfill_parser, stash_backfill_tags)

    unmapped_tags_parser = _make_sub(
        stash_sub,
        "unmapped-tags",
        help="Report Stash tags that have no matching Plex collection.",
        description=(
            "Fetches every Stash tag and compares its mapped collection title\n"
            "against the collections that currently exist in the configured Plex\n"
            "library. Writes every gap to a markdown report sorted by scene count."
        ),
        epilog="Example:\n  plexadm stash unmapped-tags --output reference/stash_unmapped_tags.md",
    )
    unmapped_tags_parser.add_argument(
        "--output",
        metavar="PATH",
        default="reference/stash_unmapped_tags.md",
        help="Markdown report path (default: reference/stash_unmapped_tags.md).",
    )
    unmapped_tags_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config.",
    )
    unmapped_tags_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    set_func(unmapped_tags_parser, stash_unmapped_tags)

    rename_tags_parser = _make_sub(
        stash_sub,
        "rename-tags",
        help="Rename the Stash tags backing the composition taxonomy (Solo, FFM, Lesbian, etc.).",
        description=(
            "Renames the Stash tags that classify_scene() reads for composition backfill\n"
            "(e.g. 'Category: Solo' -> 'Composition: Solo') to match the new Plex taxonomy.\n"
            "\n"
            "This is a prerequisite for `plexadm collection rename-categories\n"
            "--include-composition`: composition matching compares Stash tag names and\n"
            "Plex-collection-derived tag names by exact string, so renaming the Plex\n"
            "collections without also renaming these Stash tags breaks that matching.\n"
            "Run this first, update GROUP_SINGLE_FEMALE/GROUP_MULTI_FEMALE_HEADCOUNT/\n"
            "GROUP_MULTI_FEMALE_ACTIVITY in stash_backfill_tags.py to the new names in the\n"
            "same change, then run rename-categories --include-composition."
        ),
        epilog="Example:\n  plexadm stash rename-tags --dry-run",
    )
    rename_tags_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config.",
    )
    rename_tags_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    set_func(rename_tags_parser, stash_rename_tags)

    apply_review_parser = _make_sub(
        stash_sub,
        "apply-review",
        help="Apply human-reviewed composition-category removals to Plex.",
        description=(
            "Reads a JSON review file produced by `stash backfill-tags` and removes\n"
            "the surviving remove-candidate memberships. Ambiguous entries are\n"
            "skipped unless --include-ambiguous is supplied and the human reviewer\n"
            "has added a collection_to_remove field."
        ),
        epilog="Example:\n  plexadm stash apply-review reference/stash_backfill_review.json --dry-run",
    )
    apply_review_parser.add_argument(
        "review_file",
        metavar="REVIEW_FILE",
        help="Human-reviewed JSON file produced by `stash backfill-tags`.",
    )
    apply_review_parser.add_argument(
        "--include-ambiguous",
        action="store_true",
        help="Also apply ambiguous entries that a reviewer gave a collection_to_remove field.",
    )
    apply_review_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    set_func(apply_review_parser, stash_apply_review)

    sync_tags_parser = _make_sub(
        stash_sub,
        "sync-tags",
        help="Sync manual Plex collection membership as Stash tags.",
        description=(
            "Walks every non-smart Plex collection (excluding BROKEN, CORRUPT,\n"
            "and auto-managed prefixes like '01: Category:', '02: Studio:', etc.)\n"
            "and tags the corresponding Stash scenes with the derived tag name\n"
            "(leading sort prefix stripped, e.g. '00A: FAVORITES' → 'FAVORITES').\n"
            "\n"
            "Safe to re-run: existing tags are preserved and duplicates are skipped."
        ),
        epilog="Example:\n  plexadm stash sync-tags",
    )
    sync_tags_parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default="WARNING",
        dest="log_level",
        help="Python logging level: DEBUG, INFO, WARNING (default), ERROR.",
    )
    sync_tags_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config.",
    )
    set_func(sync_tags_parser, stash_sync_tags)


def _build_completion_commands(sub: Any) -> None:
    completion_parser = _make_sub(
        sub,
        "completion",
        help="Manage cached Plex names used by shell tab-completion.",
        description=(
            "Refresh the local collection, studio, and writer name cache used by\n"
            "bash, zsh, and fish completion. Tab completion itself never contacts Plex."
        ),
        epilog="Example:\n  plexadm completion refresh-cache",
    )
    completion_sub = _add_subparsers(
        completion_parser,
        dest="completion_command",
        title="completion subcommands",
    )
    refresh = _make_sub(
        completion_sub,
        "refresh-cache",
        help="Fetch collection, studio, and writer names from Plex for completion.",
        description=(
            "Fetch current collection, studio, and writer names from Plex and write\n"
            "them to ~/.plexadm/completion-cache.json. Run this periodically to keep\n"
            "dynamic name completion current."
        ),
        epilog="Example:\n  plexadm completion refresh-cache",
    )
    set_func(refresh, refresh_completion_cache)


def _build_inventory_commands(sub: Any) -> None:
    inventory_parser = _make_sub(
        sub,
        "inventory",
        help="Snapshot and diff every video's full collection membership over time.",
        description=(
            "Distinct from plexadm's own audit trail (which only records what plexadm itself\n"
            "did): this records what the state actually looks like right now, regardless of\n"
            "what changed it - so drift from any source (a stray Plex Web edit, an agent, "
            "anything) can be pinpointed by diffing snapshots, rather than reconstructed after\n"
            "the fact from server logs. Requires an [inventory] section (at least 'url') in\n"
            "the config file, pointing at an OpenSearch cluster."
        ),
        epilog=("Examples:\n  plexadm inventory snapshot\n  plexadm inventory diff"),
    )
    inventory_sub = _add_subparsers(inventory_parser, dest="inventory_command", title="inventory subcommands")

    snapshot_parser = _make_sub(
        inventory_sub,
        "snapshot",
        help="Record one document per video with its current full state.",
        description=(
            "Write one document per video to the configured OpenSearch index, capturing\n"
            "rating_key, title, title_sort, date_added, studio, writers, directors, the full\n"
            "sorted list of collections it currently belongs to, and its file path(s), tagged\n"
            "with a shared run_id/timestamp for this run. Also correlates each video's file\n"
            "path(s) against Stash's own path index and records the matching Stash scene id(s)\n"
            "by default (~15-20% slower than skipping it) - unless no [stash] endpoint is\n"
            "configured, in which case Stash correlation is always skipped regardless of flags."
        ),
        epilog=("Examples:\n  plexadm inventory snapshot\n  plexadm inventory snapshot --no-stash-ids"),
    )
    snapshot_parser.add_argument(
        "--no-stash-ids",
        action="store_false",
        dest="with_stash_ids",
        help="Skip correlating each video's file path(s) against Stash's own path index - on by "
        "default, since it pages the entire Stash library over GraphQL and is noticeably slower "
        "(~15-20%%) than a plain snapshot.",
    )
    snapshot_parser.add_argument(
        "--stash-endpoint",
        metavar="URL",
        dest="stash_endpoint",
        default=None,
        help="Override the Stash base URL from config. Only takes effect when the config file "
        "already has a [stash] endpoint configured and --no-stash-ids wasn't passed - it cannot "
        "force Stash correlation on when the config file has none configured at all.",
    )
    set_func(snapshot_parser, inventory_snapshot)

    diff_parser = _make_sub(
        inventory_sub,
        "diff",
        help="Compare two snapshots and report every video whose collections changed.",
        description=(
            "Defaults to the two most recent snapshots. For each video whose collection set\n"
            "changed, cross-checks plexadm's own audit trail (when it's configured with an\n"
            "OpenSearch sink) for a matching add/remove event in that time window, and flags\n"
            "any change with none as UNATTRIBUTED - the case where something other than\n"
            "plexadm changed it."
        ),
        epilog="Example:\n  plexadm inventory diff",
    )
    diff_parser.add_argument("--run-a", dest="run_a", metavar="RUN_ID", default=None, help="Older snapshot run_id.")
    diff_parser.add_argument("--run-b", dest="run_b", metavar="RUN_ID", default=None, help="Newer snapshot run_id.")
    diff_parser.add_argument(
        "--no-attribution",
        action="store_true",
        help="Skip cross-checking the plexadm-audit trail; just report raw changes.",
    )
    set_func(diff_parser, inventory_diff)


def _build_catalog_commands(sub: Any) -> None:
    catalog_parser = _make_sub(
        sub,
        "catalog",
        help="Export the library to JSON and build taxonomy suggestion reports from it.",
        description=(
            "Read-only. 'export' writes every video with its writer and collection ids to one\n"
            "JSON file; 'suggest' analyses that file, without contacting Plex, and writes a\n"
            "markdown report of suggested changes for you to review. Neither changes Plex or\n"
            "any reference file. Both files contain real writer names: keep them out of git."
        ),
        epilog="Examples:\n  plexadm catalog export\n  plexadm catalog suggest",
    )
    catalog_sub = _add_subparsers(catalog_parser, dest="catalog_command", title="catalog subcommands")

    export_parser = _make_sub(
        catalog_sub,
        "export",
        help="Write every video with its writer and collection ids to a JSON file.",
        description=(
            "Write one JSON file holding every video (rating key, titles, studio, writers with\n"
            "ids, collection tags with ids, file paths), every collection (rating key, tag id,\n"
            "smart flag, filter) and every writer (id, video count). Takes about a minute."
        ),
        epilog="Example:\n  plexadm catalog export --output /tmp/library.json",
    )
    export_parser.add_argument(
        "--output",
        metavar="PATH",
        help=f"Where to write the JSON (default: {DEFAULT_CATALOG_NAME} in PLEXADM_REFERENCE_DIR, else reference/).",
    )
    set_func(export_parser, catalog_export)

    suggest_parser = _make_sub(
        catalog_sub,
        "suggest",
        help="Write a markdown report of taxonomy suggestions from an export (no Plex access).",
        description=(
            "Analyse an export and write a new markdown report suggesting: Trans MTF and redhead\n"
            "writers missing from the reference files (and an audit of the redhead file), videos\n"
            "for a redhead-exclusive collection, title patterns for popular '01:' collections,\n"
            "videos with writers but no composition, and more title-check terms. Changes nothing."
        ),
        epilog="Example:\n  plexadm catalog suggest",
    )
    suggest_parser.add_argument(
        "--input",
        metavar="PATH",
        help=f"Export to analyse (default: {DEFAULT_CATALOG_NAME} in the reference directory).",
    )
    suggest_parser.add_argument(
        "--output",
        metavar="PATH",
        help="Report path (default: taxonomy_suggestions_<timestamp>.md in the reference directory).",
    )
    suggest_parser.add_argument(
        "--reference-dir",
        metavar="PATH",
        help=(
            "Directory for the writer files, export and report (default: PLEXADM_REFERENCE_DIR, else reference/; "
            f"writer files fall back to {INSTALLED_REFERENCE_DIR})."
        ),
    )
    suggest_parser.add_argument(
        "--title-rules",
        metavar="PATH",
        help="Script whose add-search patterns are already covered (default: set_tags_based_on_title.sh).",
    )
    suggest_parser.add_argument(
        "--min-members",
        type=int,
        default=50,
        metavar="N",
        help="Only suggest title patterns for '01:' collections with at least N videos (default: 50).",
    )
    set_func(suggest_parser, catalog_suggest)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argcomplete.autocomplete(parser)
    args = parser.parse_args(argv)
    audit.configure(load_logging_config(args.config))
    audit.set_invocation_context(rule=args.func.__name__, argv=sys.argv)
    if args.command == "top" and args.source in {"scenes-without-studios", "unrated-scenes"}:
        args.scenes = True
    start = time.monotonic()
    try:
        result = int(args.func(args) or 0)
    except KeyboardInterrupt:
        audit.log_event(
            audit.AuditEvent(action="interrupted", level="WARNING", title=f"Interrupted during '{args.func.__name__}'")
        )
        print(fail("Interrupted."))
        return 130
    except Exception as exc:
        audit.log_error(str(exc), exc=exc)
        print(fail(str(exc)))
        return 1
    finally:
        audit.log_event(
            audit.AuditEvent(
                action="timing",
                title=f"'{args.func.__name__}' finished",
                details={"duration_seconds": round(time.monotonic() - start, 3)},
            )
        )
    if audit.has_failures():
        print(fail("One or more audit log writes failed during this run - see above."))
        return 1
    return result
