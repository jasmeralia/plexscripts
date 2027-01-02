"""Composition taxonomy and the pairs of collections that contradict each other.

A video normally carries one composition. The `77: Comp Review:` collections surface the videos
whose memberships cannot all be true, or need a second look.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

COMPOSITION_PREFIX = "01: Composition: "
# Kept by `collection sync-single-writer-no-composition` and `sync-multi-writer-no-composition`;
# a smart filter cannot count writers.
SINGLE_WRITER_COLLECTION = "70: Single Writer without Composition"
MULTI_WRITER_COLLECTION = "70: Multi Writer without Composition"
LESBIAN_COLLECTION = "01: Activity: Lesbian"

COMP_REVIEW_PREFIX = "77: Comp Review: "
ALL_CONFLICTS_COLLECTION = f"{COMP_REVIEW_PREFIX}All Conflicts"
FFF_ORGY_REVIEW_COLLECTION = f"{COMP_REVIEW_PREFIX}FFF Only Orgy"

# The order decides how a pair is named: "Solo/MF Only", never "MF Only/Solo".
COMPOSITIONS = (
    "Solo",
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
)

# Every pair of compositions not listed here is a conflict.
_COMPATIBLE = frozenset(
    frozenset(pair)
    for pair in (
        # All-female headcounts sit under the Female Only umbrella, as does an all-female orgy.
        ("FF Only", "Female Only"),
        ("FFF+", "Female Only"),
        ("Orgy", "Female Only"),
        # Orgy, gangbang and reverse gangbang need 4+ people. Both gangbangs include men, so
        # FFF+ (all female) only fits Orgy, and FFFM (one man) does not fit Gangbang.
        ("Gangbang", "Orgy"),
        ("Reverse Gangbang", "Orgy"),
        ("FFFM", "Orgy"),
        ("FFFM", "Reverse Gangbang"),
        ("FFF+", "Orgy"),
        # Twosome is the generic two-person tag.
        ("Twosome", "MF Only"),
        ("Twosome", "TF Only"),
        ("Twosome", "FF Only"),
        ("Twosome", "Female Only"),
    )
)

# Lesbian is an activity, so it fits any composition that can hold girl-girl action. These cannot,
# or (TF Only, TTF) are deliberately tracked apart from it.
_LESBIAN_CONFLICTS = ("Solo", "MF Only", "TF Only", "MMF", "TTF", "Gangbang")


@dataclass(frozen=True)
class ConflictPair:
    title: str  # the review collection for this pair
    first: str  # the two collections that contradict each other
    second: str


def composition_collection(name: str) -> str:
    return f"{COMPOSITION_PREFIX}{name}"


def conflict_pairs() -> list[ConflictPair]:
    pairs = [
        ConflictPair(f"{COMP_REVIEW_PREFIX}{a}/{b}", composition_collection(a), composition_collection(b))
        for a, b in combinations(COMPOSITIONS, 2)
        if frozenset((a, b)) not in _COMPATIBLE
    ]
    pairs += [
        ConflictPair(f"{COMP_REVIEW_PREFIX}{name}/Lesbian", composition_collection(name), LESBIAN_COLLECTION)
        for name in _LESBIAN_CONFLICTS
    ]
    return pairs


def conflicting_collections(title: str) -> frozenset[str]:
    """Every collection that contradicts membership in `title`."""
    pairs = conflict_pairs()
    return frozenset(
        [pair.second for pair in pairs if pair.first == title] + [pair.first for pair in pairs if pair.second == title]
    )
