from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

# Titles credit these when the writer is not known; they are never a particular person.
PLACEHOLDER_WRITERS = frozenset({"tbd", "unknown"})
HAIR_PREFIX = "01: Hair:"


def normalize_title(title: str) -> str:
    return title.replace(" - ", " - ").replace(" – ", " - ").replace("\xa0", " ")


def writers_from_title(title: str) -> list[str]:
    writer_segment = normalize_title(title).split(" - ", 1)[0]
    return sorted({writer.strip() for writer in writer_segment.split(",") if writer.strip()})


def replace_writer_in_title(title: str, old: str, new: str) -> str:
    """Replace an exact (case-insensitive) writer name within a title's writer segment
    (the part before " - "), leaving the rest of the title untouched."""
    normalized = normalize_title(title)
    parts = normalized.split(" - ", 1)
    writer_segment = parts[0]
    rest = parts[1:]
    names = [new if name.strip().lower() == old.strip().lower() else name.strip() for name in writer_segment.split(",")]
    new_segment = ", ".join(names)
    return " - ".join([new_segment, *rest])


def read_writer_file(path: str | Path) -> list[str]:
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def writer_names(video: Any) -> set[str]:
    return {str(writer).strip().lower() for writer in getattr(video, "writers", []) or []}


def all_listed_co_writers(names: Iterable[str], listed: Iterable[str]) -> bool:
    """Whether there are two or more distinct writers and every one of them is listed."""
    writers = {name.strip().casefold() for name in names}
    allowed = {name.strip().casefold() for name in listed} - PLACEHOLDER_WRITERS
    return len(writers) > 1 and writers <= allowed


def has_other_hair_color(collections: Iterable[str], color: str) -> bool:
    """Whether any '01: Hair:' tag names something other than `color`, 'Unknown' included."""
    wanted = f"{HAIR_PREFIX} {color}".casefold()
    return any(title.startswith(HAIR_PREFIX) and title.casefold() != wanted for title in collections)


def missing_title_writers(video: Any) -> list[str]:
    existing = writer_names(video)
    return [writer for writer in writers_from_title(video.title) if writer.lower() not in existing]
