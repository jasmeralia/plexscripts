"""Export every video with its writer and collection ids to one JSON file. Read-only.

The export is a local reference for later analysis and changes, so they don't have to requery the
Plex API. It is distinct from `plexadm.inventory`, which records names and titles over time to
detect drift and has no ids or collection definitions.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plexadm.plex import PlexContext

SCHEMA_VERSION = 1
# Plex returns full (untruncated) tag lists for several ids in one request; section listings don't.
DEFAULT_BATCH_SIZE = 200


def build_catalog(ctx: PlexContext, *, batch_size: int = DEFAULT_BATCH_SIZE) -> dict[str, Any]:
    """Read the whole library section into a JSON-serialisable dict.

    A video's `collections` are its stored tags, so smart collections never appear there; their
    definitions are in the top-level `collections` list.
    """
    keys = [str(video.ratingKey) for video in ctx.section.all()]
    elements: list[Any] = []
    for start in range(0, len(keys), batch_size):
        batch = keys[start : start + batch_size]
        root = ctx.server.query(f"/library/metadata/{','.join(batch)}")
        found = {element.get("ratingKey"): element for element in (root if root is not None else [])}
        missing = [key for key in batch if key not in found]
        if missing:
            raise ValueError(f"Plex returned no metadata for rating key(s): {', '.join(missing)}")
        elements.extend(found[key] for key in batch)

    plex_collections = list(ctx.section.collections())
    rating_keys_by_guid = {str(c.guid): int(c.ratingKey) for c in plex_collections if c.guid}
    titles = Counter(str(c.title) for c in plex_collections if not c.smart)
    rating_keys_by_title = {
        str(c.title): int(c.ratingKey) for c in plex_collections if not c.smart and titles[str(c.title)] == 1
    }

    videos: list[dict[str, Any]] = []
    tag_ids: dict[int, int] = {}
    writer_names: dict[int, str] = {}
    writer_counts: Counter[int] = Counter()
    for element in elements:
        collections: list[dict[str, Any]] = []
        for tag in element.findall("Collection"):
            title = str(tag.get("tag"))
            rating_key = rating_keys_by_guid.get(str(tag.get("guid"))) or rating_keys_by_title.get(title)
            tag_id = int(str(tag.get("id")))
            if rating_key is not None:
                tag_ids[rating_key] = tag_id
            collections.append({"id": tag_id, "rating_key": rating_key, "title": title})

        writers: list[dict[str, Any]] = []
        for tag in element.findall("Writer"):
            writer_id, name = int(str(tag.get("id"))), str(tag.get("tag"))
            writer_names[writer_id] = name
            writer_counts[writer_id] += 1
            writers.append({"id": writer_id, "name": name})

        added_at = element.get("addedAt")
        duration = element.get("duration")
        title = str(element.get("title"))
        videos.append(
            {
                "rating_key": int(str(element.get("ratingKey"))),
                "guid": element.get("guid"),
                "title": title,
                "title_sort": element.get("titleSort") or title,
                "studio": element.get("studio"),
                "added_at": datetime.fromtimestamp(int(added_at), UTC).isoformat() if added_at else None,
                "duration_ms": int(duration) if duration else None,
                "writers": sorted(writers, key=lambda writer: writer["name"]),
                "collections": sorted(collections, key=lambda entry: entry["title"]),
                "file_paths": sorted(str(part.get("file")) for part in element.findall("Media/Part")),
            }
        )

    # A collection with no members has no tag on any video; the filter choices may still list it.
    choices: dict[str, list[int]] = {}
    for choice in ctx.section.listFilterChoices("collection"):
        choices.setdefault(str(choice.title), []).append(int(choice.key))

    collection_entries: list[dict[str, Any]] = []
    for collection in plex_collections:
        title = str(collection.title)
        rating_key = int(collection.ratingKey)
        # An empty collection is tagged on no video, so fall back to an unambiguous filter choice.
        fallback = choices.get(title, [])
        unambiguous = fallback[0] if not collection.smart and len(fallback) == 1 else None
        collection_entries.append(
            {
                "rating_key": rating_key,
                "tag_id": tag_ids.get(rating_key, unambiguous),
                "title": title,
                "smart": bool(collection.smart),
                "item_count": int(collection.childCount or 0),
                "filter_uri": str(collection.content) if collection.smart else None,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "section": {
            "key": ctx.section.key,
            "title": str(ctx.section.title),
            "machine_identifier": ctx.server.machineIdentifier,
        },
        "collections": sorted(collection_entries, key=lambda entry: (entry["title"], entry["rating_key"])),
        "writers": sorted(
            ({"id": key, "name": name, "video_count": writer_counts[key]} for key, name in writer_names.items()),
            key=lambda writer: (writer["name"], writer["id"]),
        ),
        "videos": videos,
    }


def write_catalog(catalog: dict[str, Any], path: Path) -> None:
    """Write atomically, so an interrupted export never leaves a truncated reference file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Each run gets its own temporary file, so concurrent exports can't corrupt each other.
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f"{path.name}.", suffix=".tmp", delete=False
    ) as handle:
        partial = Path(handle.name)
    try:
        partial.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def load_catalog(path: Path) -> dict[str, Any]:
    catalog = json.loads(path.read_text(encoding="utf-8"))
    version = catalog.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ValueError(f"Unsupported export schema version {version!r} in {path} - re-run 'plexadm catalog export'.")
    return catalog
