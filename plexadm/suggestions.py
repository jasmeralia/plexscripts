"""Suggest taxonomy changes from a library export (`plexadm.catalog`). Never contacts Plex.

Everything here is a suggestion for review: nothing changes Plex, a reference file or a script.
Videos tagged '99: LOCKED' are left out of every analysis.
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import cached_property
from typing import Any
from urllib.parse import parse_qsl

from plexadm.comp_review import COMPOSITION_PREFIX, composition_collection
from plexadm.plex import LOCKED_COLLECTION
from plexadm.writers import (
    HAIR_PREFIX,
    PLACEHOLDER_WRITERS,
    all_listed_co_writers,
    has_other_hair_color,
    normalize_title,
)

TRANS_COLLECTION = "01: Attributes: Trans MTF"
RED_HAIR = "01: Hair: Red"
REDHEAD_EXCLUSIVE = "01: Theme: Redhead Exclusive"
NON_SEXUAL = "01: Category: Non-Sexual"
FEMALE_ONLY = composition_collection("Female Only")
SOLO = composition_collection("Solo")
TITLE_CHECKS_COLLECTION = "77: Misc Review: No Composition Title Checks"
MULTIPLE_WRITER_COLLECTION = "70: Multiple Writers without Composition"

# Female-only or mixed female/male content. Orgy and Twosome say nothing about who is in them.
TRANS_DISQUALIFYING = frozenset(
    composition_collection(name)
    for name in ("FF Only", "FFF+", "Female Only", "MF Only", "MMF", "FFM", "FFFM", "Gangbang", "Reverse Gangbang")
)
# How many trans performers each trans composition has, so the other writers can be explained.
TRANS_SLOTS = {composition_collection("TF Only"): 1, composition_collection("FFT"): 1, composition_collection("TTF"): 2}

DEFAULT_MIN_MEMBERS = 50
PHRASE_PRECISION = 0.8
PHRASE_SUPPORT = 8
VARIANT_PRECISION = 0.5
VARIANT_SUPPORT = 3
VARIANT_SIMILARITY = 0.8
MIN_NEW_VIDEOS = 3
PATTERNS_PER_COLLECTION = 5
TERM_PRECISION = 0.85
TERM_SUPPORT = 10
MAX_LEARNED_TERMS = 25
MAX_WRITER_SHARE = 0.6  # a phrase mostly on one writer's videos is their name or series, not a pattern
MAX_OTHER_WORD_SHARE = 0.25  # new matches on a different word ("red" matching "Redemption") to reject a pattern
# Attributes describe performers, so a phrase that merely co-occurs with one is a coincidence.
NAME_VARIANT_ONLY_PREFIXES = ("01: Attributes:",)

_STOPWORD_TEXT = (
    "a all an and another are as at be by for from get gets got has have he her hers him his i in is it its just me "
    "more my of off on one or our out she so that the their them they this to up us we what when who with you your "
    "episode message part ppv scene video vol"
)
STOPWORDS = frozenset(_STOPWORD_TEXT.split())
# Composition words worth trying in the title-check filter even without statistical backing.
COMPOSITION_SYNONYMS = (
    "3some",
    "4some",
    "bbg",
    "bff",
    "blowbang",
    "couple",
    "duo",
    "foursome",
    "friends",
    "gang bang",
    "gangbang",
    "gbg",
    "gg",
    "girls",
    "joi",
    "lesbians",
    "masturbat",
    "mfm",
    "mmf",
    "reverse",
    "roommate",
    "sisters",
    "threesome",
    "trio",
    "twins",
)


@dataclass(frozen=True)
class Video:
    rating_key: int
    title: str
    studio: str | None
    writers: tuple[str, ...]
    collections: frozenset[str]

    @property
    def locked(self) -> bool:
        return LOCKED_COLLECTION in self.collections

    @cached_property
    def compositions(self) -> frozenset[str]:
        return frozenset(c for c in self.collections if c.startswith(COMPOSITION_PREFIX))

    @cached_property
    def hair(self) -> frozenset[str]:
        """Hair colors set on the video. Unknown is not a color."""
        unknown = f"{HAIR_PREFIX} Unknown"
        return frozenset(c for c in self.collections if c.startswith(HAIR_PREFIX) and c != unknown)

    @property
    def solo(self) -> bool:
        """Solo content is what the Solo composition says it is, whatever the writer count."""
        return SOLO in self.collections


def videos_from_catalog(catalog: dict[str, Any]) -> list[Video]:
    return [
        Video(
            rating_key=entry["rating_key"],
            title=entry["title"],
            studio=entry.get("studio"),
            writers=tuple(writer["name"].strip() for writer in entry.get("writers", [])),
            collections=frozenset(collection["title"] for collection in entry.get("collections", [])),
        )
        for entry in catalog["videos"]
    ]


def _unlocked(videos: Iterable[Video]) -> list[Video]:
    return [video for video in videos if not video.locked]


def _keys(names: Iterable[str]) -> set[str]:
    return {name.strip().casefold() for name in names}


def _by_writer(videos: list[Video]) -> dict[str, tuple[str, list[Video]]]:
    """Unlocked videos per writer, keyed case-insensitively, without placeholder writers."""
    writers: dict[str, tuple[str, list[Video]]] = {}
    for video in _unlocked(videos):
        for name in {writer.casefold(): writer for writer in video.writers}.values():
            if name.casefold() not in PLACEHOLDER_WRITERS:
                writers.setdefault(name.casefold(), (name, []))[1].append(video)
    return writers


# --- Trans MTF --------------------------------------------------------------------------------


@dataclass
class TransCandidate:
    name: str
    trans_videos: list[Video]
    disqualifying: Counter[str] = field(default_factory=Counter)

    @property
    def solo_videos(self) -> int:
        return sum(1 for video in self.trans_videos if video.solo)


@dataclass
class TransResult:
    candidates: list[TransCandidate] = field(default_factory=list)
    likely_partners: list[TransCandidate] = field(default_factory=list)
    disqualified: list[TransCandidate] = field(default_factory=list)
    unidentified: list[Video] = field(default_factory=list)  # Trans MTF videos crediting no listed writer


def find_trans_candidates(videos: list[Video], reference: Iterable[str]) -> TransResult:
    listed = _keys(reference)
    result = TransResult(
        unidentified=[
            video
            for video in _unlocked(videos)
            if TRANS_COLLECTION in video.collections and not _keys(video.writers) & listed
        ]
    )
    for key, (name, appearances) in _by_writer(videos).items():
        trans = [video for video in appearances if TRANS_COLLECTION in video.collections]
        if key in listed or not trans:
            continue
        disqualifying = Counter(c for video in appearances for c in video.compositions & TRANS_DISQUALIFYING)
        candidate = TransCandidate(name, trans, disqualifying)
        if disqualifying:
            result.disqualified.append(candidate)
        elif all(_explained_by_listed(video, listed) for video in trans):
            result.likely_partners.append(candidate)
        else:
            result.candidates.append(candidate)
    for group in (result.candidates, result.likely_partners, result.disqualified):
        group.sort(key=lambda c: (-c.solo_videos, -len(c.trans_videos), c.name))
    return result


def _explained_by_listed(video: Video, listed: set[str]) -> bool:
    """Whether listed writers already fill every trans slot in the video's composition."""
    slots = [TRANS_SLOTS[c] for c in video.compositions if c in TRANS_SLOTS]
    return bool(slots) and sum(1 for writer in video.writers if writer.casefold() in listed) >= max(slots)


# --- Redheads ---------------------------------------------------------------------------------


@dataclass
class HairCandidate:
    name: str
    red_videos: list[Video]
    solo_red: int
    other_solo_colors: Counter[str]
    other_colors: Counter[str]
    unexplained_videos: int = 0


@dataclass
class HairResult:
    strong: list[HairCandidate] = field(default_factory=list)
    weak: list[HairCandidate] = field(default_factory=list)
    disqualified: list[HairCandidate] = field(default_factory=list)


def _solo(videos: list[Video]) -> list[Video]:
    return [video for video in videos if video.solo]


def other_colors(videos: Iterable[Video]) -> Counter[str]:
    return Counter(c.removeprefix(f"{HAIR_PREFIX} ") for video in videos for c in video.hair - {RED_HAIR})


def find_redhead_candidates(videos: list[Video], reference: Iterable[str]) -> HairResult:
    listed = _keys(reference)
    result = HairResult()
    for key, (name, appearances) in _by_writer(videos).items():
        red = [video for video in appearances if RED_HAIR in video.hair]
        if key in listed or not red:
            continue
        solo = _solo(appearances)
        candidate = HairCandidate(
            name=name,
            red_videos=red,
            solo_red=sum(1 for video in solo if RED_HAIR in video.hair),
            other_solo_colors=other_colors(solo),
            other_colors=other_colors(appearances),
            unexplained_videos=sum(1 for video in red if not _keys(video.writers) & listed),
        )
        if candidate.other_solo_colors:
            result.disqualified.append(candidate)
        elif candidate.solo_red:
            result.strong.append(candidate)
        else:
            result.weak.append(candidate)
    result.strong.sort(key=lambda c: (-c.solo_red, -len(c.red_videos), c.name))
    result.weak.sort(key=lambda c: (-c.unexplained_videos, -len(c.red_videos), c.name))
    result.disqualified.sort(key=lambda c: (-len(c.red_videos), c.name))
    return result


@dataclass
class AuditEntry:
    name: str
    solo_red: int
    colors: Counter[str]
    rating_keys: list[int]


@dataclass
class RedheadAudit:
    conflicts: list[AuditEntry] = field(default_factory=list)
    no_evidence: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)


def audit_redheads(videos: list[Video], reference: Iterable[str]) -> RedheadAudit:
    writers = _by_writer(videos)
    audit = RedheadAudit()
    for listed in sorted({name.strip() for name in reference}, key=str.casefold):
        if listed.casefold() not in writers:
            audit.not_found.append(listed)
            continue
        name, appearances = writers[listed.casefold()]
        solo = _solo(appearances)
        conflicting = [video for video in solo if video.hair - {RED_HAIR}]
        if conflicting:
            audit.conflicts.append(
                AuditEntry(
                    name=name,
                    solo_red=sum(1 for video in solo if RED_HAIR in video.hair),
                    colors=other_colors(solo),
                    rating_keys=[video.rating_key for video in conflicting],
                )
            )
        elif not any(RED_HAIR in video.hair for video in appearances):
            audit.no_evidence.append(name)
    return audit


@dataclass
class RedheadExclusive:
    confirmed: list[Video]
    if_candidates_accepted: list[Video]
    other_hair: list[Video]  # every writer listed, but another hair color is tagged


def find_redhead_exclusive(
    videos: list[Video], reference: Iterable[str], candidates: Iterable[str]
) -> RedheadExclusive:
    """Videos with two or more writers who are all redheads and no other hair color tagged.

    A TBD writer is never a redhead.
    """
    listed = _keys(reference)
    accepted = listed | _keys(candidates)
    result = RedheadExclusive([], [], [])
    for video in _unlocked(videos):
        other_hair = has_other_hair_color(video.collections, "Red")
        if all_listed_co_writers(video.writers, listed):
            (result.other_hair if other_hair else result.confirmed).append(video)
        elif not other_hair and all_listed_co_writers(video.writers, accepted):
            result.if_candidates_accepted.append(video)
    return result


# --- Videos without a composition --------------------------------------------------------------


@dataclass
class WithoutComposition:
    multiple: list[Video]
    single: list[Video]
    no_writers: list[Video]


def _uncomposed(videos: list[Video]) -> list[Video]:
    return [video for video in _unlocked(videos) if not video.compositions and NON_SEXUAL not in video.collections]


def find_without_composition(videos: list[Video]) -> WithoutComposition:
    uncomposed = sorted(_uncomposed(videos), key=lambda video: (video.studio or "", video.title))
    return WithoutComposition(
        multiple=[video for video in uncomposed if len(video.writers) > 1],
        single=[video for video in uncomposed if len(video.writers) == 1],
        no_writers=[video for video in uncomposed if not video.writers],
    )


# --- Title patterns ----------------------------------------------------------------------------


# Collections, and collection prefixes, whose videos a rule never adds.
Exclusions = tuple[frozenset[str], tuple[str, ...]]


def _add_search_calls(script: str) -> Iterable[list[str]]:
    """The arguments of each `collection add-search` line of a shell script."""
    for line in script.replace("\\\n", " ").splitlines():
        if "add-search" not in line or line.lstrip().startswith("#"):
            continue
        words = shlex.split(line, comments=True)
        yield words[words.index("add-search") + 1 :]


def parse_title_exclusions(script: str) -> dict[str, Exclusions]:
    exclusions: dict[str, Exclusions] = {}
    for arguments in _add_search_calls(script):
        options: dict[str, list[str]] = {"--exclude-collection": [], "--exclude-collection-prefix": []}
        for option, value in zip(arguments, arguments[1:], strict=False):
            if option in options:
                options[option].append(value)
        if any(options.values()):
            exclusions[arguments[0]] = (
                frozenset(options["--exclude-collection"]),
                tuple(options["--exclude-collection-prefix"]),
            )
    return exclusions


def parse_title_rules(script: str) -> dict[str, list[str]]:
    """The patterns each `collection add-search` line of a shell script already searches for."""
    rules: dict[str, list[str]] = {}
    for arguments in _add_search_calls(script):
        patterns = rules.setdefault(arguments[0], [])
        for word in arguments[1:]:
            if word.startswith("--"):
                break
            patterns.append(word.lower())
    return rules


def plex_title_match(pattern: str, title: str) -> bool:
    """Whether Plex's title filter would return this title for `pattern`.

    Established against the live server, not documented by Plex: ignoring case, each word of the
    pattern must start a whitespace-separated word of the title, in order, with gaps allowed.
    Leading spaces do nothing; a trailing space excludes a match ending on the title's last word.
    """
    wanted = pattern.casefold().split()
    words = title.casefold().split()
    position = -1
    for want in wanted:
        position = next((i for i in range(position + 1, len(words)) if words[i].startswith(want)), len(words))
        if position == len(words):
            return False
    return bool(wanted) and not (pattern.endswith(" ") and position == len(words) - 1)


def _phrases(title: str) -> set[str]:
    """One to three word phrases from the part of a title after the writer names."""
    parts = normalize_title(title).split(" - ", 1)
    text = re.sub(r"\(scene #\d+\)", " ", parts[-1].lower())
    phrases = set()
    # Punctuation ends a run, so a phrase is words that sit next to each other in the title.
    for run in re.findall(r"[a-z0-9'/&-]+(?: [a-z0-9'/&-]+)*", text):
        words = run.split(" ")
        for size in (1, 2, 3):
            for start in range(len(words) - size + 1):
                gram = words[start : start + size]
                if (
                    gram[0] in STOPWORDS
                    or gram[-1] in STOPWORDS
                    or any(len(word) < 2 or not any(ch.isalpha() for ch in word) for word in gram)
                ):
                    continue
                phrases.add(" ".join(gram))
    return phrases


class _TitleIndex:
    def __init__(self, videos: list[Video]):
        self.videos = videos
        self.titles = [video.title.casefold() for video in videos]
        self.phrases = [_phrases(video.title) for video in videos]
        self.by_phrase: dict[str, set[int]] = {}
        for index, phrases in enumerate(self.phrases):
            for phrase in phrases:
                self.by_phrase.setdefault(phrase, set()).add(index)
        self.writer_names = {writer.casefold() for video in videos for writer in video.writers}
        self.writer_words = {word for name in self.writer_names for word in name.split()}
        self._matches: dict[str, frozenset[int]] = {}

    def matches(self, pattern: str) -> frozenset[int]:
        """Videos Plex's title filter would return."""
        if pattern not in self._matches:
            words = pattern.casefold().split()
            first = words[0] if words else ""
            self._matches[pattern] = frozenset(
                i for i, title in enumerate(self.titles) if first in title and plex_title_match(pattern, title)
            )
        return self._matches[pattern]

    def mostly_other_words(self, phrase: str, new: Set[int]) -> bool:
        """Whether too many new matches are on a longer, different word than the phrase's."""
        words = [
            re.compile(rf"(?<![a-z0-9]){re.escape(word)}(?:s|es|d|ed|ing|er|ers)?(?![a-z0-9])")
            for word in phrase.split()
        ]
        other = sum(1 for i in new if not all(word.search(self.titles[i]) for word in words))
        return other > MAX_OTHER_WORD_SHARE * len(new)

    def is_writer_specific(self, phrase: str, matches: frozenset[int]) -> bool:
        """Whether a phrase is a writer's name or series. Keeps names out of git-tracked rules."""
        padded = f" {phrase} "
        if phrase in self.writer_names or any(" " in name and f" {name} " in padded for name in self.writer_names):
            return True
        writers = [{writer.casefold() for writer in self.videos[i].writers} for i in matches]
        counts = Counter(writer for names in writers for writer in names)
        if counts and counts.most_common(1)[0][1] > MAX_WRITER_SHARE * len(matches):
            return True
        for word in phrase.split():
            if word in self.writer_words:
                carrying = sum(1 for names in writers if any(word in name.split() for name in names))
                if carrying >= len(matches) / 2:
                    return True
        return False


@dataclass
class PatternSuggestion:
    pattern: str
    kind: str
    members: int
    matches: int
    new_videos: list[Video]
    alternates: list[str] = field(default_factory=list)


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _is_variant(phrase: str, collection: str) -> bool:
    leaf = collection.split(": ", 2)[-1]
    targets = {_squash(part) for part in [leaf, *leaf.split("/")]} - {""}
    squashed = _squash(phrase)
    return any(SequenceMatcher(None, squashed, target).ratio() >= VARIANT_SIMILARITY for target in targets)


def _specificity(pattern: str) -> tuple[int, int, str]:
    """Among equal candidates prefer a single word, then the longest."""
    return (len(pattern.split()), -len(pattern), pattern)


def suggest_title_patterns(
    videos: list[Video],
    collections: Iterable[str],
    rules: dict[str, list[str]],
    *,
    exclusions: dict[str, Exclusions] | None = None,
    min_members: int = DEFAULT_MIN_MEMBERS,
) -> dict[str, list[PatternSuggestion]]:
    """Title patterns that would add videos to popular collections, beyond what the rules match."""
    index = _TitleIndex(_unlocked(videos))
    results: dict[str, list[PatternSuggestion]] = {}
    for collection in sorted(collections):
        members = {i for i, video in enumerate(index.videos) if collection in video.collections}
        if len(members) < min_members:
            continue
        existing = rules.get(collection, [])
        covered: set[int] = set().union(*(index.matches(rule) for rule in existing))
        # A pattern added to a rule inherits its exclusions, so those videos would not be added.
        names, prefixes = (exclusions or {}).get(collection, (frozenset(), ()))
        covered |= {
            i
            for i, video in enumerate(index.videos)
            if video.collections & names or any(title.startswith(prefixes) for title in video.collections)
        }
        found = []
        counts = Counter(phrase for i in members for phrase in index.phrases[i])
        for phrase, count in counts.items():
            if count < VARIANT_SUPPORT:
                continue
            variant = _is_variant(phrase, collection)
            if not variant and collection.startswith(NAME_VARIANT_ONLY_PREFIXES):
                continue
            precision, support = (VARIANT_PRECISION, VARIANT_SUPPORT) if variant else (PHRASE_PRECISION, PHRASE_SUPPORT)
            if count < support or count < precision * len(index.by_phrase[phrase]):
                continue
            matches = index.matches(phrase)
            hits = len(matches & members)
            new = matches - members - covered
            if hits < support or hits < precision * len(matches) or len(new) < MIN_NEW_VIDEOS:
                continue
            if not index.mostly_other_words(phrase, new) and not index.is_writer_specific(phrase, matches):
                kind = "name variant" if variant else "associated phrase"
                found.append((phrase, kind, hits, len(matches), new))
        found.sort(key=lambda item: (item[1] != "name variant", -len(item[4]), _specificity(item[0])))
        chosen = _cover(found, index, limit=PATTERNS_PER_COLLECTION)
        if chosen:
            results[collection] = chosen
    return results


def _cover(
    found: Sequence[tuple[str, str, int, int, Set[int]]], index: _TitleIndex, *, limit: int
) -> list[PatternSuggestion]:
    """Greedily keep patterns that still add videos; note equivalents as alternates."""
    chosen: list[tuple[PatternSuggestion, set[int]]] = []
    seen: set[int] = set()
    for pattern, kind, members, matches, new in found:
        same = next((suggestion for suggestion, added in chosen if added == new), None)
        if same is not None:
            same.alternates.append(pattern)
        elif len(chosen) < limit and len(new - seen) >= min(MIN_NEW_VIDEOS, len(new)):
            videos = [index.videos[i] for i in sorted(new)]
            chosen.append((PatternSuggestion(pattern, kind, members, matches, videos), set(new)))
            seen |= new
    return [suggestion for suggestion, _ in chosen]


# --- Title check terms -------------------------------------------------------------------------


def title_filter_terms(filter_uri: str) -> list[str]:
    query = filter_uri.partition("?")[2]
    return [value.lower() for key, value in parse_qsl(query) if key == "title"]


@dataclass
class TermSuggestion:
    term: str
    composition: str
    share: float
    classified: int
    new_videos: list[Video]
    alternates: list[str] = field(default_factory=list)


@dataclass
class SynonymHit:
    term: str
    whole_word: int
    new_videos: list[Video]
    classified: int  # classified videos containing the term, and what they mostly are
    composition: str | None
    share: float


@dataclass
class TitleCheckResult:
    learned: list[TermSuggestion]
    synonyms: list[SynonymHit]


def _dominant_composition(videos: list[Video]) -> tuple[str, float]:
    """The most specific composition on the classified videos, and the share that carry it."""
    counts = Counter(composition for video in videos for composition in video.compositions)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    specific = [item for item in ranked if item[0] != FEMALE_ONLY and item[1] >= TERM_PRECISION * len(videos)]
    name, count = specific[0] if specific else ranked[0]
    return name.removeprefix(COMPOSITION_PREFIX), count / len(videos)


def suggest_title_check_terms(videos: list[Video], existing: list[str]) -> TitleCheckResult:
    index = _TitleIndex(_unlocked(videos))
    uncomposed = {video.rating_key for video in _uncomposed(index.videos)}
    pending = {i for i, video in enumerate(index.videos) if video.rating_key in uncomposed}
    pending -= set().union(*(index.matches(term) for term in existing))

    found = []
    for phrase, containing in index.by_phrase.items():
        if sum(1 for i in containing if index.videos[i].compositions) < TERM_SUPPORT:
            continue
        matches = index.matches(phrase)
        classified = [index.videos[i] for i in matches if index.videos[i].compositions]
        new = matches & pending
        if len(classified) < TERM_SUPPORT or not new:
            continue
        composition, share = _dominant_composition(classified)
        if share < TERM_PRECISION or index.mostly_other_words(phrase, new):
            continue
        if not index.is_writer_specific(phrase, matches):
            found.append((phrase, composition, share, len(classified), new))
    found.sort(key=lambda item: (-len(item[4]), _specificity(item[0])))

    learned: list[tuple[TermSuggestion, set[int]]] = []
    seen: set[int] = set()
    for term, composition, share, classified_count, new in found:
        same = next((suggestion for suggestion, added in learned if added == new), None)
        if same is not None:
            same.alternates.append(term)
        elif len(learned) < MAX_LEARNED_TERMS and new - seen:
            videos_added = [index.videos[i] for i in sorted(new)]
            learned.append((TermSuggestion(term, composition, share, classified_count, videos_added), set(new)))
            seen |= new

    synonyms = []
    for term in COMPOSITION_SYNONYMS:
        new = index.matches(term) & pending
        if term in existing or not new:
            continue
        word = re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")
        classified = [index.videos[i] for i in index.matches(term) if index.videos[i].compositions]
        usual: tuple[str | None, float] = _dominant_composition(classified) if classified else (None, 0.0)
        synonyms.append(
            SynonymHit(
                term=term,
                whole_word=sum(1 for i in new if word.search(index.titles[i])),
                new_videos=[index.videos[i] for i in sorted(new)],
                classified=len(classified),
                composition=usual[0],
                share=usual[1],
            )
        )
    synonyms.sort(key=lambda hit: (-hit.whole_word, -len(hit.new_videos), hit.term))
    return TitleCheckResult([suggestion for suggestion, _ in learned], synonyms)
