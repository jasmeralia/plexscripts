"""Render the analyses in `plexadm.suggestions` as a markdown report for review."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl

from plexadm import suggestions as s
from plexadm.comp_review import MULTI_WRITER_COLLECTION, SINGLE_WRITER_COLLECTION
from plexadm.plex import LOCK_BYPASS_COLLECTIONS

EXAMPLES = 3
KEYS_SHOWN = 8
PLEX_MATCHING = (
    "Counts follow how Plex's title filter actually behaves, which is not a substring search: each word of a "
    "pattern must start a word of the title, in order, with gaps allowed (`tight ass` matches 'Tight Little Ass', "
    "`throat` does not match 'Deepthroat'). Leading spaces do nothing, and a trailing space only excludes a title "
    "ending in that word, so the padding in existing rules such as `\" Oil \"` does not stop 'Oily' matching."
)


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("<", "&lt;")


def _table(headers: list[str], rows: Iterable[list[object]]) -> list[str]:
    body = ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    if not body:
        return ["None.", ""]
    return ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers), *body, ""]


def _keys(keys: Iterable[int]) -> str:
    listed = list(keys)
    more = f" (+{len(listed) - KEYS_SHOWN} more)" if len(listed) > KEYS_SHOWN else ""
    return ", ".join(str(key) for key in listed[:KEYS_SHOWN]) + more


def _counter(counts: Counter[str]) -> str:
    return ", ".join(f"{name.removeprefix(s.COMPOSITION_PREFIX)} {count}" for name, count in counts.most_common())


def _examples(videos: list[s.Video]) -> str:
    return "; ".join(video.title for video in videos[:EXAMPLES])


def _video_rows(videos: list[s.Video]) -> list[str]:
    return [f"- `{video.rating_key}` {_cell(video.title)}" for video in videos]


def _trans_section(result: s.TransResult) -> list[str]:
    def rows(group: list[s.TransCandidate]) -> Iterable[list[object]]:
        for c in group:
            compositions = Counter(name for video in c.trans_videos for name in video.compositions)
            yield [
                c.name,
                len(c.trans_videos),
                c.solo_videos,
                _counter(compositions),
                _keys(video.rating_key for video in c.trans_videos),
            ]

    headers = ["Writer", "Trans MTF videos", "Solo", "Compositions on them", "Rating keys"]
    ruled_out_solo = [c for c in result.disqualified if c.solo_videos]
    return [
        "## 1. Trans MTF reference candidates",
        "",
        f"Writers on `{s.TRANS_COLLECTION}` videos who are not in `writers_trans_mtf.txt` and have no "
        "female-only or mixed female/male composition anywhere.",
        "",
        "### Suggested additions",
        "",
        *_table(headers, rows(result.candidates)),
        "### Probably the female partner",
        "",
        "Listed writers already fill every trans slot on all their Trans MTF videos (TF Only and FFT have one, "
        "TTF two).",
        "",
        *_table(headers, rows(result.likely_partners)),
        "### Ruled out, but worth a look",
        "",
        "Disqualified by female-only or mixed content, yet they have a solo Trans MTF video.",
        "",
        *_table(
            [*headers, "Disqualified by"],
            ([*row, _counter(c.disqualifying)] for c, row in zip(ruled_out_solo, rows(ruled_out_solo), strict=True)),
        ),
        "### Also ruled out",
        "",
        ", ".join(_cell(c.name) for c in result.disqualified if not c.solo_videos) or "None.",
        "",
        "### Trans MTF videos crediting no listed writer",
        "",
        "The trans performer on these is unnamed, unlisted, or the tag is wrong.",
        "",
        *_table(
            ["Rating key", "Title", "Writers"],
            ([v.rating_key, v.title, ", ".join(v.writers)] for v in result.unidentified),
        ),
    ]


def _redhead_section(
    result: s.HairResult,
    audit: s.RedheadAudit,
    other_references: dict[str, list[str]],
    shared_solo: list[s.Video],
) -> list[str]:
    def also_listed(name: str) -> str:
        return ", ".join(
            filename
            for filename, names in other_references.items()
            if name.casefold() in {listed.casefold() for listed in names}
        )

    unexplained = [c for c in result.weak if c.unexplained_videos]
    return [
        "## 2. Redheads",
        "",
        f"Solo content means the `{s.SOLO}` collection, whatever the writer count. Videos with no hair color "
        "(or `Unknown`) are ignored.",
        "",
        f"{len(shared_solo)} `{s.SOLO}` videos credit more than one writer, so each counts as solo evidence for "
        f"all of them; check the tag or the writers: {_keys(video.rating_key for video in shared_solo) or 'none'}.",
        "",
        "### Suggested additions to `writers_redhead.txt`",
        "",
        "Red on at least one solo video and no other color on any solo video.",
        "",
        *_table(
            ["Writer", "Solo red", "All red", "Other colors on other videos", "Rating keys"],
            (
                [
                    c.name,
                    c.solo_red,
                    len(c.red_videos),
                    _counter(c.other_colors),
                    _keys(video.rating_key for video in c.red_videos),
                ]
                for c in result.strong
            ),
        ),
        "### Weak evidence: red only outside solo content",
        "",
        "No solo video proves it. Only writers with a red video that no listed redhead is on are shown; the "
        f"other {len(result.weak) - len(unexplained)} are probably tagged red because of a co-star.",
        "",
        *_table(
            ["Writer", "Red videos without a listed redhead", "All red", "Other colors", "Rating keys"],
            (
                [
                    c.name,
                    c.unexplained_videos,
                    len(c.red_videos),
                    _counter(c.other_colors),
                    _keys(video.rating_key for video in c.red_videos),
                ]
                for c in unexplained
            ),
        ),
        "### Not suggested: solo content has another color",
        "",
        *_table(
            ["Writer", "Solo red", "Other colors on solo videos"],
            ([c.name, c.solo_red, _counter(c.other_solo_colors)] for c in result.disqualified),
        ),
        "## Audit of `writers_redhead.txt`",
        "",
        "Names in that file are tagged red automatically, so a red tag on their videos proves nothing; another "
        "color on solo content is the signal.",
        "",
        "### Listed, but solo content has another color",
        "",
        *_table(
            ["Writer", "Solo red", "Other colors on solo videos", "Conflicting rating keys", "Also listed in"],
            (
                [c.name, c.solo_red, _counter(c.colors), _keys(c.rating_keys), also_listed(c.name)]
                for c in audit.conflicts
            ),
        ),
        "### Listed, but no video is tagged red",
        "",
        ", ".join(audit.no_evidence) or "None.",
        "",
        "### Listed, but no unlocked video in the library credits them",
        "",
        ", ".join(audit.not_found) or "None.",
        "",
    ]


def _exclusive_section(result: s.RedheadExclusive) -> list[str]:
    def rows(videos: list[s.Video]) -> Iterable[list[object]]:
        for video in videos:
            yield [
                video.rating_key,
                video.title,
                ", ".join(sorted(c.removeprefix(s.COMPOSITION_PREFIX) for c in video.compositions)),
                ", ".join(sorted(h for h in video.collections if h.startswith(s.HAIR_PREFIX) and h != s.RED_HAIR)),
            ]

    female_only = [v for v in result.confirmed if s.FEMALE_ONLY in v.compositions]
    other_genders = [v for v in result.confirmed if not v.compositions & {s.SOLO, s.FEMALE_ONLY}]
    unclassified = sum(1 for v in other_genders if not v.compositions)
    headers = ["Rating key", "Title", "Composition"]
    plain = [row[:3] for row in rows(result.confirmed)]
    if_accepted = [row[:3] for row in rows(result.if_candidates_accepted)]
    return [
        f"## 3. `{s.REDHEAD_EXCLUSIVE}`",
        "",
        "Videos with two or more writers who are all in `writers_redhead.txt` and no `01: Hair:` tag other than "
        "Red. `collection add-exclusive-writers` adds these and never removes, so videos added by hand stay. "
        "Videos that depend on a suggested redhead stay out until the name is in the file.",
        "",
        f"The smart collections built on it would hold: **{len(female_only)}** for "
        f"`00A: 150 Exclusively Redhead Lesbians` (plus Female Only), and **{len(other_genders)}** for "
        f"`00A: Exclusively Redheads with other Genders` (not Solo, not Female Only). {unclassified} of the latter "
        "have no composition at all, so that filter also picks up unclassified videos.",
        "",
        "### Qualifying",
        "",
        *_table(headers, plain),
        "### Also qualifying if the suggested redheads above are accepted",
        "",
        *_table(headers, if_accepted),
        "### Left out: all writers listed, but another hair color is tagged",
        "",
        "Either the tag is wrong or one of the listed writers is not a redhead.",
        "",
        *_table([*headers, "Other hair tags"], rows(result.other_hair)),
    ]


def _pattern(value: str) -> str:
    return f'`"{value}"`'


def _title_section(
    found: dict[str, list[s.PatternSuggestion]], rules: dict[str, list[str]], min_members: int
) -> list[str]:
    lines = [
        "## 4. Title patterns for `set_tags_based_on_title.sh`",
        "",
        f"Regular `01:` collections with at least {min_members} unlocked videos. {PLEX_MATCHING} 'Precision' is the "
        "share of matching videos already in the collection; the rest are what the pattern would add. "
        "New videos leave out those an existing rule's `--exclude-collection` options would skip. "
        f"`01: Attributes:` collections only get name variants, and a pattern must add at least {s.MIN_NEW_VIDEOS} "
        "videos. Read the examples before accepting one, and check that no pattern is a performer's name: the script "
        "is in git.",
        "",
    ]
    for collection, patterns in found.items():
        note = "" if collection in rules else " (no title rule yet)"
        lines += [
            f"### {_cell(collection)}{note}",
            "",
            *_table(
                ["Pattern", "Why", "New videos", "Precision", "Examples of new videos"],
                (
                    [
                        _pattern(p.pattern)
                        + (f" (same videos: {', '.join(p.alternates[:3])})" if p.alternates else ""),
                        p.kind,
                        len(p.new_videos),
                        f"{p.members}/{p.matches}",
                        _examples(p.new_videos),
                    ]
                    for p in patterns
                ),
            ),
        ]
    if not found:
        lines += ["None.", ""]
    return lines


def _describe_filter(catalog: dict[str, Any], filter_uri: str) -> str:
    writers = {str(w["id"]): w["name"] for w in catalog.get("writers", [])}
    tags = {str(c.get("tag_id")): c["title"] for c in catalog["collections"] if c.get("tag_id") is not None}
    parts = []
    for key, value in parse_qsl(filter_uri.partition("?")[2]):
        if key in {"type", "sort", "push", "pop", "and", "or"}:
            continue
        value = (
            writers.get(value, value) if key == "writer" else tags.get(value, value) if key == "collection" else value
        )
        parts.append(f"{key}={value}")
    return ", ".join(parts)


def _existing_note(catalog: dict[str, Any], title: str) -> str:
    for collection in catalog["collections"]:
        if collection["title"] == title:
            if collection.get("smart"):
                return (
                    f"`{title}` already exists as a smart collection (filter: "
                    f"`{_describe_filter(catalog, collection.get('filter_uri') or '')}`), so videos cannot be added to "
                    "it by hand. Its filter would need changing, or it would need replacing with a regular collection."
                )
            return f"`{title}` already exists as a regular collection."
    return f"`{title}` does not exist yet."


def _composition_gap_section(
    catalog: dict[str, Any],
    number: int,
    title: str,
    videos: list[s.Video],
    appendix: str,
    heading: str,
    *,
    kept_by: str | None = None,
) -> list[str]:
    studios = Counter(video.studio or "(no studio)" for video in videos)
    return [
        f"## {number}. {heading}",
        "",
        f"**{len(videos)}** videos (no `01: Composition:` collection, not Non-Sexual). "
        f"Full list in appendix {appendix}.",
        "",
        _existing_note(catalog, title) + (f" `{kept_by}` keeps it current." if kept_by else ""),
        "",
        "Top studios:",
        "",
        *_table(["Studio", "Videos"], ([name, count] for name, count in studios.most_common(10))),
    ]


def _title_check_section(catalog: dict[str, Any], terms: list[str], result: s.TitleCheckResult) -> list[str]:
    return [
        f"## 7. Expanding `{s.TITLE_CHECKS_COLLECTION}`",
        "",
        f"Current title terms: {', '.join(f'`{term}`' for term in terms) or 'none found'}. Each suggestion is a "
        "further `title` term for that filter, matched the same way as in section 4.",
        "",
        "### Learned from classified videos",
        "",
        f"At least {s.TERM_PRECISION:.0%} of the classified videos containing the term share the composition shown.",
        "",
        *_table(
            ["Term", "Usually", "Share", "Classified videos", "Uncomposed videos it finds", "Examples"],
            (
                [
                    _pattern(t.term) + (f" (same videos: {', '.join(t.alternates[:3])})" if t.alternates else ""),
                    t.composition,
                    f"{t.share:.0%}",
                    t.classified,
                    len(t.new_videos),
                    _examples(t.new_videos),
                ]
                for t in result.learned
            ),
        ),
        "### Composition words",
        "",
        "Not statistically backed. A term whose whole-word count is far below its total mostly hits longer words.",
        "",
        *_table(
            ["Term", "Uncomposed videos", "As a whole word", "Classified videos with it are mostly", "Examples"],
            (
                [
                    f"`{h.term}`",
                    len(h.new_videos),
                    h.whole_word,
                    f"{h.composition} {h.share:.0%} of {h.classified}" if h.composition else "none classified",
                    _examples(h.new_videos),
                ]
                for h in result.synonyms
            ),
        ),
    ]


def build_report(
    catalog: dict[str, Any],
    *,
    trans_reference: list[str],
    redhead_reference: list[str],
    other_hair_references: dict[str, list[str]],
    title_rules: dict[str, list[str]],
    title_exclusions: dict[str, s.Exclusions],
    min_members: int = s.DEFAULT_MIN_MEMBERS,
) -> tuple[str, dict[str, int]]:
    """The markdown report and its headline counts."""
    videos = s.videos_from_catalog(catalog)
    locked = sum(1 for video in videos if video.locked)
    trans = s.find_trans_candidates(videos, trans_reference)
    redheads = s.find_redhead_candidates(videos, redhead_reference)
    audit = s.audit_redheads(videos, redhead_reference)
    exclusive = s.find_redhead_exclusive(videos, redhead_reference, [c.name for c in redheads.strong])
    gaps = s.find_without_composition(videos)
    popular = [
        c["title"]
        for c in catalog["collections"]
        if not c.get("smart") and c["title"].startswith("01:") and c["title"] not in LOCK_BYPASS_COLLECTIONS
    ]
    patterns = s.suggest_title_patterns(
        videos, popular, title_rules, exclusions=title_exclusions, min_members=min_members
    )
    terms = next(
        (
            s.title_filter_terms(c.get("filter_uri") or "")
            for c in catalog["collections"]
            if c["title"] == s.TITLE_CHECKS_COLLECTION
        ),
        [],
    )
    checks = s.suggest_title_check_terms(videos, terms)

    counts = {
        "Trans MTF writers to add": len(trans.candidates),
        "Probably female partners (not suggested)": len(trans.likely_partners),
        "Redheads to add (solo evidence)": len(redheads.strong),
        "Redheads with weak evidence only": sum(1 for c in redheads.weak if c.unexplained_videos),
        "Listed redheads with conflicting solo colors": len(audit.conflicts),
        "Listed redheads with no video in the library": len(audit.not_found),
        "Redhead Exclusive videos": len(exclusive.confirmed),
        "More if suggested redheads are accepted": len(exclusive.if_candidates_accepted),
        "Title patterns suggested": sum(len(found) for found in patterns.values()),
        "Multiple writers without composition": len(gaps.multiple),
        "Single writer without composition": len(gaps.single),
        "Title-check terms (learned)": len(checks.learned),
        "Title-check composition words": len(checks.synonyms),
    }
    lines = [
        "# Taxonomy suggestions",
        "",
        f"From the library export of {catalog['generated_at']} ({len(videos)} videos). Suggestions only: nothing in "
        "Plex, no reference file and no script has been changed.",
        "",
        *_table(["Analysis", "Count"], ([name, count] for name, count in counts.items())),
        "## Rules applied everywhere",
        "",
        f"- The {locked} `99: LOCKED` videos are left out of every analysis, including as evidence.",
        "- `TBD` and `Unknown` are not writers to suggest, but they do count towards a video's writer count.",
        "- Writer names are matched ignoring case. Aliases are not merged.",
        "- Rating keys identify videos in the export JSON.",
        "",
        *_trans_section(trans),
        *_redhead_section(
            redheads,
            audit,
            other_hair_references,
            [video for video in videos if video.solo and not video.locked and len(video.writers) > 1],
        ),
        *_exclusive_section(exclusive),
        *_title_section(patterns, title_rules, min_members),
        *_composition_gap_section(
            catalog,
            5,
            MULTI_WRITER_COLLECTION,
            gaps.multiple,
            "A",
            "Multiple writers, no composition",
            kept_by="collection sync-multi-writer-no-composition",
        ),
        *_composition_gap_section(
            catalog,
            6,
            SINGLE_WRITER_COLLECTION,
            gaps.single,
            "B",
            "Single writer, no composition",
            kept_by="collection sync-single-writer-no-composition",
        ),
        f"{len(gaps.no_writers)} further videos without a composition have no writer at all: "
        f"{_keys(video.rating_key for video in gaps.no_writers) or 'none'}.",
        "",
        *_title_check_section(catalog, terms, checks),
        "## Appendix A: multiple writers, no composition",
        "",
        *_video_rows(gaps.multiple),
        "",
        "## Appendix B: single writer, no composition",
        "",
        *_video_rows(gaps.single),
        "",
    ]
    return "\n".join(lines), counts
