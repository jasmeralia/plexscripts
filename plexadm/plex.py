from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote

from plexapi.exceptions import BadRequest
from plexapi.server import PlexServer
from plexapi.utils import joinArgs

from plexadm.audit import AuditEvent, log_event
from plexadm.config import PlexConfig, load_config
from plexadm.console import warn

LOCKED_COLLECTION = "99: LOCKED"
NO_STUDIO_COLLECTION = "75: NO STUDIO"
UNRATED_COLLECTION = "76: UNRATED"

# Review collections that are always ordered by title, whether regular or smart.
TITLE_SORTED_PREFIX = "77:"
_ALPHA_COLLECTION_SORT = 1  # Plex's collectionSort value for "alphabetical"
# Smart filter sort values that already mean "by title, ascending".
_TITLE_SORTS = frozenset({"titleSort", "titleSort:asc", "movie.titleSort", "movie.titleSort:asc"})

# Format/technical-metadata collections, not content descriptors - membership here reflects a
# fact about the file itself (duration, orientation, rating, studio presence, filename), not a
# judgment call about the content, so '99: LOCKED' videos should still get tagged into them like
# any other video. Distinct from every other collection, where LOCKED means "never touch this
# video's membership, full stop."
LOCK_BYPASS_COLLECTIONS = frozenset(
    {
        "01: Category: Short Videos",
        "01: Category: Vertical Video",
        UNRATED_COLLECTION,
        NO_STUDIO_COLLECTION,
        "01: Category: PPV",
    }
)

# LOCKED_COLLECTION itself is exempt too - toggling '99: LOCKED' membership is how a video's
# lock gets set/unset in the first place, so it can't be subject to its own guard.
_LOCK_GUARD_EXEMPT = LOCK_BYPASS_COLLECTIONS | {LOCKED_COLLECTION}


class PlexContext:
    def __init__(self, config: PlexConfig):
        self.config = config
        self.server = PlexServer(config.base_url, config.token)
        self.section = self.server.library.section(config.section_name)

    @classmethod
    def from_config(cls, config_path: str | None = None) -> PlexContext:
        return cls(load_config(config_path))

    def collection(self, name: str) -> Any:
        collection = self.section.collection(name)
        if str(collection.title).lower() != name.lower():
            raise LookupError(f"Collection '{name}' not found")
        return collection

    def all_videos(self, *, reload: bool = False) -> list[Any]:
        videos = list(self.section.all())
        if reload:
            for video in videos:
                reload_if_partial(video, force=True)
        return videos

    def search(
        self, *, filters: dict[str, Any] | None = None, sort: str = "titleSort", reload: bool = False, **kwargs: Any
    ) -> list[Any]:
        videos = list(self.section.search(filters=filters, sort=sort, **kwargs))
        if reload:
            for video in videos:
                reload_if_partial(video)
        return videos


def scan_library(ctx: PlexContext, *, poll_interval: float = 5.0) -> None:
    """Trigger a scan of the configured library section and wait for that scan to finish.

    When available, use the X-Plex-Activity response header to track this request. Some
    Plex versions omit it for library scans, so fall back to the section's active scan
    activity and refreshing status.
    """
    server = ctx.server
    previous_activity_ids = _library_update_activity_ids(server)
    response = server._session.get(
        server.url(f"/library/sections/{ctx.section.key}/refresh"),
        headers=server._headers(),
        timeout=server._timeout,
    )
    response.raise_for_status()
    activity_id = response.headers.get("X-Plex-Activity")
    log_event(
        AuditEvent(
            action="library_scan",
            title="Plex library scan",
            details={"section": str(ctx.section.title), "activity_id": activity_id},
        )
    )

    print("Waiting for Plex library scan to complete...")
    target_activity_ids = {activity_id} if activity_id else _section_scan_activity_ids(server, ctx.section)
    if not target_activity_ids:
        # Some Plex versions omit X-Plex-Activity from the scan response. In that case
        # use the library's active scan activity, preferring one that appeared after our
        # request and checking the section's refreshing flag as a final fallback.
        current = _library_update_activity_ids(server)
        target_activity_ids = current - previous_activity_ids
        if not target_activity_ids:
            target_activity_ids = current if len(current) == 1 else set()
        ctx.section.reload()
        if not target_activity_ids and not ctx.section.refreshing:
            # Give a queued scan one polling interval to appear in Plex's activity/status API.
            time.sleep(poll_interval)
            current = _library_update_activity_ids(server)
            target_activity_ids = _section_scan_activity_ids(server, ctx.section) or current - previous_activity_ids
            if not target_activity_ids:
                target_activity_ids = current if len(current) == 1 else set()
            ctx.section.reload()

    while True:
        active_ids = _library_update_activity_ids(server)
        ctx.section.reload()
        scan_active = bool(target_activity_ids & active_ids) or bool(ctx.section.refreshing)
        if not scan_active:
            break
        time.sleep(poll_interval)


def _library_update_activity_ids(server: Any) -> set[str]:
    return {activity.uuid for activity in server.activities if activity.type == "library.update.section"}


def _section_scan_activity_ids(server: Any, section: Any) -> set[str]:
    """Return active library-scan activity IDs associated with a section when possible."""
    matches = set()
    for activity in server.activities:
        if activity.type != "library.update.section":
            continue
        attrs = getattr(getattr(activity, "_data", None), "attrib", {})
        section_id = attrs.get("librarySectionID") or attrs.get("librarySectionId")
        if section_id is not None:
            if str(section_id) == str(section.key):
                matches.add(activity.uuid)
        elif getattr(activity, "subtitle", None) == section.title:
            matches.add(activity.uuid)
    return matches


def reload_if_partial(item: Any, *, force: bool = False) -> Any:
    if force:
        item.reload()
        return item
    is_partial = getattr(item, "isPartialObject", None)
    if callable(is_partial) and is_partial():
        item.reload()
    return item


def collection_titles(video: Any) -> set[str]:
    return {str(collection) for collection in getattr(video, "collections", []) or []}


def has_collection(video: Any, name: str) -> bool:
    wanted = name.lower()
    return any(title.lower() == wanted for title in collection_titles(video))


def _drop_locked(items: list[Any]) -> list[Any]:
    """Filter out videos tagged '99: LOCKED' - that tag means plexadm must never add or
    remove any of the video's collection memberships, regardless of which command is
    asking. Checked once here rather than per-command so the guarantee holds for every
    caller, present and future."""
    kept = []
    for item in items:
        reload_if_partial(item)
        if has_collection(item, LOCKED_COLLECTION):
            print(warn(f"Skipping '{item.title}' - locked ('{LOCKED_COLLECTION}')"))
            continue
        kept.append(item)
    return kept


def _mutation_level_and_details(dry_run: bool, details: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if dry_run:
        return "DEBUG", {**details, "dry_run": True}
    return "INFO", details


def _add_to_collection(collection: Any, items: list[Any]) -> None:
    """Add items, recreating the collection if Plex has orphaned it.

    Real bug found live: Plex eventually deletes the database tag behind a regular collection that
    has been emptied, and then rejects every add to it with a 400. It is not transient, so retrying
    cannot help; a new collection of the same name gets a new tag. The collection is empty, so only
    hand-set artwork, summary and the like are lost.
    """
    try:
        collection.addItems(items)
    except BadRequest as exc:
        # plexapi also raises BadRequest without asking the server; those start with no status code.
        if not str(exc).startswith("(400)"):
            raise
        collection.reload()
        if collection.smart or collection.childCount:
            raise
        title = str(collection.title)
        print(warn(f"Plex rejects additions to the empty collection '{title}' - recreating it"))
        section = collection.section()
        sorted_by_title = collection.collectionSort == _ALPHA_COLLECTION_SORT
        delete_collection(collection)
        create_collection(section, title=title, items=items, sort_by_title=sorted_by_title)


def add_items(collection: Any, items: Iterable[Any], *, dry_run: bool = False) -> int:
    item_list = list(items)
    if str(collection.title) not in _LOCK_GUARD_EXEMPT:
        item_list = _drop_locked(item_list)
    if item_list:
        if not dry_run:
            _add_to_collection(collection, item_list)
        level, details = _mutation_level_and_details(dry_run, {})
        for item in item_list:
            log_event(
                AuditEvent(
                    action="add",
                    level=level,
                    title=item.title,
                    rating_key=getattr(item, "ratingKey", None),
                    collection=str(collection.title),
                    details=details,
                )
            )
    return len(item_list)


def remove_items(collection: Any, items: Iterable[Any], *, dry_run: bool = False) -> int:
    item_list = list(items)
    if str(collection.title) not in _LOCK_GUARD_EXEMPT:
        item_list = _drop_locked(item_list)
    if item_list:
        if not dry_run:
            collection.removeItems(item_list)
        level, details = _mutation_level_and_details(dry_run, {})
        for item in item_list:
            log_event(
                AuditEvent(
                    action="remove",
                    level=level,
                    title=item.title,
                    rating_key=getattr(item, "ratingKey", None),
                    collection=str(collection.title),
                    details=details,
                )
            )
    return len(item_list)


def set_studio(video: Any, studio: str, *, dry_run: bool = False) -> bool:
    if has_collection(video, LOCKED_COLLECTION):
        print(warn(f"Skipping '{video.title}' - locked ('{LOCKED_COLLECTION}')"))
        return False
    old_studio = getattr(video, "studio", None)
    if not dry_run:
        video.edit(**{"studio.value": studio, "label.locked": 1})
    level, details = _mutation_level_and_details(dry_run, {"old_studio": old_studio, "new_studio": studio})
    log_event(
        AuditEvent(
            action="edit_studio",
            level=level,
            title=video.title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def lock_title_and_sort_title(video: Any, *, dry_run: bool = False) -> bool:
    """Lock title and sort title to their current values, so agent refresh/matching can't
    silently overwrite manually-curated titles (e.g. merged-duplicate items whose title was
    picked by hand from among several release names).

    Deliberately not subject to the `99: LOCKED` collection-membership guard (unlike
    `rename_title`, which actually changes the title value): this only locks each field to
    whatever it already is, so it preserves existing metadata rather than altering it - the
    exact thing `99: LOCKED` exists to protect against doesn't apply here.
    """
    title = str(video.title)
    sort_title = str(getattr(video, "titleSort", None) or title)
    if not dry_run:
        video.edit(**{"title.value": title, "title.locked": 1, "titleSort.value": sort_title, "titleSort.locked": 1})
    level, details = _mutation_level_and_details(dry_run, {"title": title, "sort_title": sort_title})
    log_event(
        AuditEvent(
            action="lock_title",
            level=level,
            title=video.title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def rename_title(video: Any, new_title: str, *, dry_run: bool = False) -> bool:
    """Rename a video's title and sort title together, then lock both.

    Real bug found live: two Rin-writer videos' rendered titles used mismatched capitalization
    of the same writer name across otherwise-identical scenes, purely a title-text typo (their
    actual `writer` tag was already consistent). Locks both fields after renaming for the same
    reason as `lock_title_and_sort_title` - so agent refresh/matching can't silently revert it.
    """
    if has_collection(video, LOCKED_COLLECTION):
        print(warn(f"Skipping '{video.title}' - locked ('{LOCKED_COLLECTION}')"))
        return False
    old_title = str(video.title)
    if not dry_run:
        video.edit(**{"title.value": new_title, "title.locked": 1, "titleSort.value": new_title, "titleSort.locked": 1})
    level, details = _mutation_level_and_details(dry_run, {"old_title": old_title})
    log_event(
        AuditEvent(
            action="rename_title",
            level=level,
            title=new_title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def add_writer(video: Any, writer_names: list[str], *, dry_run: bool = False) -> bool:
    """Add writer_names to video's writer list.

    Rejects "unknown" (case-insensitive) outright rather than adding it: this project's
    canonical placeholder for an unidentified writer is "TBD" (see e.g.
    `plexadm tools fix-dl-scene-name`'s default prefix), and this is the single
    centralized point every writer addition goes through - blocking it here keeps a
    second, redundant placeholder value from ever creeping back in, without needing the
    same check duplicated at every call site.
    """
    filtered = [name for name in writer_names if name.strip().lower() != "unknown"]
    if len(filtered) != len(writer_names):
        print(warn(f"Skipping 'Unknown' writer on '{video.title}' - use 'TBD' instead"))
    if not filtered:
        return False
    if has_collection(video, LOCKED_COLLECTION):
        print(warn(f"Skipping '{video.title}' - locked ('{LOCKED_COLLECTION}')"))
        return False
    if not dry_run:
        video.addWriter(filtered, True)
    level, details = _mutation_level_and_details(dry_run, {"writers": filtered})
    log_event(
        AuditEvent(
            action="add_writer",
            level=level,
            title=video.title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def remove_writer(video: Any, writer_names: list[str], *, dry_run: bool = False) -> bool:
    if has_collection(video, LOCKED_COLLECTION):
        print(warn(f"Skipping '{video.title}' - locked ('{LOCKED_COLLECTION}')"))
        return False
    if not dry_run:
        video.removeWriter(writer_names, True)
    level, details = _mutation_level_and_details(dry_run, {"writers": writer_names})
    log_event(
        AuditEvent(
            action="remove_writer",
            level=level,
            title=video.title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def mark_watched(video: Any, *, dry_run: bool = False) -> bool:
    """Mark a video as watched and record the successful mutation in the audit log."""
    if not dry_run:
        video.markPlayed()
    level, details = _mutation_level_and_details(dry_run, {})
    log_event(
        AuditEvent(
            action="mark_watched",
            level=level,
            title=video.title,
            rating_key=getattr(video, "ratingKey", None),
            details=details,
        )
    )
    return True


def rename_collection(collection: Any, new_title: str, *, dry_run: bool = False) -> None:
    """Rename a collection's title AND sort title together.

    Real bug found live: the taxonomy migration's bulk rename only ever called editTitle(),
    leaving every renamed collection's titleSort pointing at its old name - e.g. "01: Activity:
    Anal" sorted as "01: Category: Anal", grouping it with collections it no longer belongs
    with. A rename with no sort_title override always means "this is now called X", so title and
    sort title should always move together unless a caller explicitly wants something else.

    A rename onto the `77:` prefix also orders the collection's items by title.
    """
    old_title = str(collection.title)
    if not dry_run:
        collection.editTitle(new_title)
        collection.editSortTitle(new_title)
    level, details = _mutation_level_and_details(dry_run, {"old_title": old_title})
    log_event(AuditEvent(action="rename_collection", level=level, title=new_title, details=details))
    if new_title.startswith(TITLE_SORTED_PREFIX):
        if not dry_run:
            collection.reload()  # so the sort event below carries the new title
        if collection.smart:
            sort_smart_collection_by_title(collection, dry_run=dry_run)
        else:
            sort_collection_by_title(collection, dry_run=dry_run)


def sort_collection_by_title(collection: Any, *, dry_run: bool = False) -> bool:
    """Order a regular collection's items alphabetically; returns False if it already is.

    Smart collections cannot be changed this way - see `sort_smart_collection_by_title`.
    """
    if getattr(collection, "collectionSort", None) == _ALPHA_COLLECTION_SORT:
        return False
    if not dry_run:
        collection.sortUpdate("alpha")
    level, details = _mutation_level_and_details(dry_run, {"sort": "alpha"})
    log_event(AuditEvent(action="sort_collection", level=level, title=str(collection.title), details=details))
    return True


def sort_smart_collection_by_title(collection: Any, *, dry_run: bool = False) -> bool:
    """Order a smart collection by title; returns False if it already is.

    A smart collection's order is the sort in its filter URI. Only that parameter is rewritten, in
    place, so the rest of the filter, the ratingKey and any artwork survive. Membership of a filter
    with a `limit` depends on its sort, so changing one changes which videos it holds.
    """
    base, _, query = str(collection.content).partition("?")
    params = query.split("&")
    # Plex hands the value back URL-encoded ("titleSort%3Aasc").
    old_sort = next((unquote(param.removeprefix("sort=")) for param in params if param.startswith("sort=")), None)
    if old_sort in _TITLE_SORTS:
        return False
    if old_sort is None:
        params.append("sort=titleSort")
    else:
        params = ["sort=titleSort" if param.startswith("sort=") else param for param in params]
    if not dry_run:
        server = collection._server
        uri = f"{base}?{'&'.join(params)}"
        server.query(f"{collection.key}/items{joinArgs({'uri': uri})}", method=server._session.put)
    level, details = _mutation_level_and_details(dry_run, {"sort": "titleSort", "old_sort": old_sort})
    log_event(AuditEvent(action="sort_collection", level=level, title=str(collection.title), details=details))
    return True


def create_collection(
    section: Any, *, title: str, items: Iterable[Any], dry_run: bool = False, sort_by_title: bool = False
) -> int:
    """Create a regular (non-smart) collection seeded with items.

    Plex requires at least one item to create a manual collection at all - there's no "create
    empty, add items later" path for these, unlike smart collections. Distinct audit action
    name from `create_smart_collection`'s "create_collection" so the two are distinguishable in
    the audit trail after the fact.
    """
    item_list = list(items)
    if title not in _LOCK_GUARD_EXEMPT:
        item_list = _drop_locked(item_list)
    if not item_list:
        return 0
    created = None
    if not dry_run:
        created = section.createCollection(title=title, items=item_list)
    level, details = _mutation_level_and_details(dry_run, {"item_count": len(item_list)})
    log_event(AuditEvent(action="create_manual_collection", level=level, title=title, details=details))
    if created is not None and (sort_by_title or title.startswith(TITLE_SORTED_PREFIX)):
        sort_collection_by_title(created)
    return len(item_list)


def delete_collection(collection: Any, *, dry_run: bool = False) -> None:
    title = str(collection.title)
    if not dry_run:
        collection.delete()
    level, details = _mutation_level_and_details(dry_run, {})
    log_event(AuditEvent(action="delete_collection", level=level, title=title, details=details))


def collection_filter_key(section: Any, title: str) -> str:
    """Resolve a collection's title to the ID Plex's smart filter query language expects.

    That ID comes from `section.listFilterChoices("collection")` - a *different* ID space from
    the collection's own `.ratingKey`. Confirmed live: passing `.ratingKey` doesn't error, it
    silently matches a different, unrelated collection instead (a 5-item one instead of the
    intended 1985-item one), which is a much worse failure mode than a clear error.
    """
    matches = [choice.key for choice in section.listFilterChoices("collection") if choice.title == title]
    if not matches:
        raise ValueError(f"No collection filter choice found for {title!r} - check the title is exact.")
    if len(matches) > 1:
        raise ValueError(f"Multiple collection filter choices found for {title!r} - expected exactly one.")
    return matches[0]


def _resolve_collection_filter(section: Any, filters: dict[str, Any]) -> dict[str, Any]:
    """Resolve a top-level "collection" smart-filter value given as a title string via
    `collection_filter_key`. Callers should always pass the collection's title as a plain
    string here, the same way "writer" and "studio" filters already take plain name strings
    elsewhere in this file - if a caller passes an int, it's trusted as already-resolved and
    left untouched.
    """
    if "collection" not in filters or not isinstance(filters["collection"], str):
        return filters
    return {**filters, "collection": collection_filter_key(section, filters["collection"])}


def create_smart_collection(
    section: Any,
    *,
    title: str,
    sort: Any,
    filters: dict[str, Any],
    dry_run: bool = False,
) -> None:
    filters = _resolve_collection_filter(section, filters)
    if title.startswith(TITLE_SORTED_PREFIX):
        sort = "titleSort"
    if not dry_run:
        section.createCollection(title=title, smart=True, sort=sort, filters=filters)
    level, details = _mutation_level_and_details(dry_run, {"filters": filters})
    log_event(AuditEvent(action="create_collection", level=level, title=title, details=details))


def update_smart_collection_filters(
    collection: Any,
    *,
    section: Any,
    sort: Any,
    filters: dict[str, Any],
    dry_run: bool = False,
) -> None:
    """Replace an existing smart collection's filters (and sort) by deleting and recreating it.

    Real bug found live: plexapi's `Collection.updateFilters()` can leave the collection's
    cached membership index permanently stuck at 0 items, even though the new filter is valid
    (the identical query run fresh via `section.search()` returns the correct results) - and
    this survives both `collection.refresh()` and a full Plex container restart. Deleting and
    recreating the collection with the same title/sort/filters reliably fixes it, since a
    freshly created smart collection builds its index at creation time - the same code path
    every other smart collection already relies on. This loses the collection's ratingKey and
    any hand-set custom artwork, but every smart collection in this codebase is looked up by
    title (never a stored ratingKey) and is auto-managed/derived rather than hand-curated, so
    neither loss matters here.
    """
    title = str(collection.title)
    delete_collection(collection, dry_run=dry_run)
    create_smart_collection(section, title=title, sort=sort, filters=filters, dry_run=dry_run)
