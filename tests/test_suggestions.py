from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from plexadm import cli, suggestions
from plexadm.catalog import write_catalog

TRANS = "01: Attributes: Trans MTF"
RED = "01: Hair: Red"
BLONDE = "01: Hair: Blonde"
SOLO = "01: Composition: Solo"
FEMALE_ONLY = "01: Composition: Female Only"
MF = "01: Composition: MF Only"
TF = "01: Composition: TF Only"
LOCKED = "99: LOCKED"


def _videos(*specs: tuple[Any, ...]) -> list[suggestions.Video]:
    """Each spec is (title, writers, collections)."""
    return [
        suggestions.Video(
            rating_key=key, title=title, studio="Studio", writers=tuple(writers), collections=frozenset(c)
        )
        for key, (title, writers, c) in enumerate(specs, 1)
    ]


class TestTransCandidates:
    def test_lists_unlisted_writers_from_trans_videos(self) -> None:
        videos = _videos(
            ("a", ["New Star"], [TRANS, SOLO]),
            ("b", ["Listed Star"], [TRANS, SOLO]),
        )

        result = suggestions.find_trans_candidates(videos, ["listed star"])

        assert [c.name for c in result.candidates] == ["New Star"]
        assert result.candidates[0].solo_videos == 1

    def test_female_only_or_mixed_content_disqualifies(self) -> None:
        videos = _videos(
            ("a", ["Partner One", "Listed Star"], [TRANS, TF]),
            ("b", ["Partner One"], [FEMALE_ONLY]),
            ("c", ["Partner Two", "Listed Star"], [TRANS]),
            ("d", ["Partner Two"], [MF]),
        )

        result = suggestions.find_trans_candidates(videos, ["Listed Star"])

        assert result.candidates == []
        assert {c.name for c in result.disqualified} == {"Partner One", "Partner Two"}

    def test_empty_composition_does_not_disqualify(self) -> None:
        videos = _videos(("a", ["New Star"], [TRANS]), ("b", ["New Star"], []))

        result = suggestions.find_trans_candidates(videos, [])

        assert [c.name for c in result.candidates] == ["New Star"]

    def test_partner_explained_by_listed_co_star_is_separated(self) -> None:
        videos = _videos(("a", ["Partner", "Listed Star"], [TRANS, TF]))

        result = suggestions.find_trans_candidates(videos, ["Listed Star"])

        assert result.candidates == []
        assert [c.name for c in result.likely_partners] == ["Partner"]

    def test_solo_means_the_solo_composition_not_one_writer(self) -> None:
        videos = _videos(("a", ["New Star"], [TRANS]), ("b", ["New Star"], [TRANS, SOLO]))

        result = suggestions.find_trans_candidates(videos, [])

        assert result.candidates[0].solo_videos == 1

    def test_ignores_locked_videos_and_placeholder_writers(self) -> None:
        videos = _videos(("a", ["New Star"], [TRANS, LOCKED]), ("b", ["TBD"], [TRANS]))

        result = suggestions.find_trans_candidates(videos, [])

        assert result.candidates == []


class TestUnidentifiedTransVideos:
    def test_lists_trans_videos_with_no_listed_writer(self) -> None:
        videos = _videos(("a", ["Someone", "TBD"], [TRANS]), ("b", ["Listed Star"], [TRANS]))

        result = suggestions.find_trans_candidates(videos, ["Listed Star"])

        assert [v.rating_key for v in result.unidentified] == [1]


class TestRedheadCandidates:
    def test_solo_red_evidence_is_strong_and_co_star_only_is_weak(self) -> None:
        videos = _videos(
            ("a", ["Solo Red"], [RED, SOLO]),
            ("b", ["Co Star", "Other"], [RED]),
        )

        result = suggestions.find_redhead_candidates(videos, [])

        assert [c.name for c in result.strong] == ["Solo Red"]
        assert {c.name for c in result.weak} == {"Co Star", "Other"}

    def test_a_different_hair_color_on_solo_content_disqualifies(self) -> None:
        videos = _videos(("a", ["Dyer"], [RED, SOLO]), ("b", ["Dyer"], [BLONDE, SOLO]))

        result = suggestions.find_redhead_candidates(videos, [])

        assert result.strong == [] and result.weak == []
        assert [c.name for c in result.disqualified] == ["Dyer"]

    def test_unset_hair_and_multi_writer_colors_do_not_disqualify(self) -> None:
        videos = _videos(
            ("a", ["Keeper"], [RED, SOLO]),
            ("b", ["Keeper"], [SOLO]),
            ("c", ["Keeper"], ["01: Hair: Unknown", SOLO]),
            ("d", ["Keeper", "Other"], [BLONDE]),
        )

        result = suggestions.find_redhead_candidates(videos, [])

        assert [c.name for c in result.strong] == ["Keeper"]

    def test_locked_videos_are_ignored(self) -> None:
        videos = _videos(("a", ["Keeper"], [RED, SOLO]), ("b", ["Keeper"], [BLONDE, SOLO, LOCKED]))

        result = suggestions.find_redhead_candidates(videos, [])

        assert [c.name for c in result.strong] == ["Keeper"]

    def test_a_single_writer_video_outside_the_solo_composition_is_not_solo_content(self) -> None:
        videos = _videos(("a", ["Red Alone"], [RED]), ("b", ["Mixed"], [RED, SOLO]), ("c", ["Mixed"], [BLONDE]))

        result = suggestions.find_redhead_candidates(videos, [])

        assert [c.name for c in result.weak] == ["Red Alone"]
        assert [c.name for c in result.strong] == ["Mixed"]
        assert result.strong[0].other_colors == {"Blonde": 1}
        assert result.disqualified == []

    def test_weak_candidates_count_videos_not_explained_by_a_listed_redhead(self) -> None:
        videos = _videos(("a", ["Co Star", "Listed"], [RED]), ("b", ["Co Star", "Other"], [RED]))

        result = suggestions.find_redhead_candidates(videos, ["Listed"])

        weak = {c.name: c.unexplained_videos for c in result.weak}
        assert weak["Co Star"] == 1


class TestRedheadAudit:
    def test_flags_conflicting_colors_missing_names_and_missing_evidence(self) -> None:
        videos = _videos(
            ("a", ["Conflicted"], [RED, SOLO]),
            ("b", ["Conflicted"], [RED, BLONDE, SOLO]),
            ("c", ["Unproven"], []),
            ("d", ["Fine"], [RED, SOLO]),
            ("e", ["Fine"], [BLONDE]),
        )

        audit = suggestions.audit_redheads(videos, ["Conflicted", "Unproven", "Fine", "Absent"])

        assert [c.name for c in audit.conflicts] == ["Conflicted"]
        assert audit.conflicts[0].rating_keys == [2]
        assert audit.no_evidence == ["Unproven"]
        assert audit.not_found == ["Absent"]


class TestRedheadExclusive:
    def test_requires_every_writer_to_be_a_redhead(self) -> None:
        videos = _videos(
            ("a", ["Red One", "Red Two"], [FEMALE_ONLY]),
            ("b", ["Red One", "Other"], [RED]),
            ("c", ["Red One"], [RED]),
            ("d", ["Red One", "Red Two"], [LOCKED]),
            ("e", ["Red One", "TBD"], [RED]),
            ("f", ["Red One", "Candidate"], [RED]),
        )

        result = suggestions.find_redhead_exclusive(videos, ["Red One", "Red Two"], ["Candidate"])

        assert [v.rating_key for v in result.confirmed] == [1]
        assert [v.rating_key for v in result.if_candidates_accepted] == [6]

    def test_another_hair_color_on_the_video_disqualifies_it(self) -> None:
        videos = _videos(
            ("red", ["Red One", "Red Two"], [RED]),
            ("untagged", ["Red One", "Red Two"], []),
            ("blonde", ["Red One", "Red Two"], [RED, BLONDE]),
            ("unknown", ["Red One", "Red Two"], ["01: Hair: Unknown"]),
            ("would qualify", ["Red One", "Candidate"], [BLONDE]),
        )

        result = suggestions.find_redhead_exclusive(videos, ["Red One", "Red Two"], ["Candidate"])

        assert [v.rating_key for v in result.confirmed] == [1, 2]
        assert [v.rating_key for v in result.other_hair] == [3, 4]
        assert result.if_candidates_accepted == []

    def test_a_placeholder_in_the_reference_file_is_still_not_a_redhead(self) -> None:
        videos = _videos(("a", ["Red One", "TBD"], [RED]), ("b", ["Red One", "Unknown"], [RED]))

        result = suggestions.find_redhead_exclusive(videos, ["Red One", "TBD"], ["Unknown"])

        assert result.confirmed == [] and result.if_candidates_accepted == []


class TestWithoutComposition:
    def test_splits_by_writer_count_and_skips_non_sexual_and_locked(self) -> None:
        videos = _videos(
            ("multi", ["A", "B"], []),
            ("single", ["A"], [RED]),
            ("classified", ["A"], [SOLO]),
            ("non-sexual", ["A"], ["01: Category: Non-Sexual"]),
            ("locked", ["A"], [LOCKED]),
            ("nobody", [], []),
        )

        result = suggestions.find_without_composition(videos)

        assert [v.title for v in result.multiple] == ["multi"]
        assert [v.title for v in result.single] == ["single"]
        assert [v.title for v in result.no_writers] == ["nobody"]


class TestPlexTitleMatch:
    """Behaviour confirmed against the live server's title filter."""

    @pytest.mark.parametrize(
        ("pattern", "title", "expected"),
        [
            ("ass", "Writer - Asshole Fever", True),
            ("throat", "Writer - Deepthroat", False),
            (" oil ", "Writer - Oily Show", True),
            ("blow", "Writer - Zero Blowjob", True),
            ("blow ", "Writer - Zero Blowjob", False),
            ("tight ass", "Writer - Tight Little Ass", True),
            ("ass tight", "Writer - Tight Little Ass", False),
            ("girl girl", "Writer - Girl Time", False),
            ("face", "Writer - #MyFace", False),
        ],
    )
    def test_matches_word_starts_in_order(self, pattern: str, title: str, expected: bool) -> None:
        assert suggestions.plex_title_match(pattern, title) is expected


class TestTitleRules:
    def test_reads_patterns_and_ignores_options(self) -> None:
        script = """
        # "$PLEXADM" collection add-search "commented" "nope"
        "$PLEXADM" collection add-search "01: Prop: Oil" " Oil " 'Oily'
        "$PLEXADM" collection add-search "01: Composition: Solo" "myself" --exclude-collection-prefix "01: Composition:"
        """

        rules = suggestions.parse_title_rules(script)

        assert rules == {"01: Prop: Oil": [" oil ", "oily"], "01: Composition: Solo": ["myself"]}

    def test_reads_the_exclusions_of_a_rule(self) -> None:
        script = (
            '"$PLEXADM" collection add-search "01: Composition: Solo" "myself" '
            '--exclude-collection-prefix "01: Composition:" --exclude-collection "01: Activity: Lesbian"\n'
        )

        assert suggestions.parse_title_exclusions(script) == {
            "01: Composition: Solo": (frozenset({"01: Activity: Lesbian"}), ("01: Composition:",))
        }


def _many(count: int, title: str, collections: list[str], *, start: int = 0) -> list[tuple[Any, ...]]:
    return [
        (f"Writer {i % 5} - {title} number {i}", [f"Writer {i % 5}"], collections) for i in range(start, start + count)
    ]


class TestTitleSuggestions:
    def test_suggests_a_phrase_strongly_tied_to_a_popular_collection(self) -> None:
        videos = _videos(
            *_many(12, "Massage Table", ["01: Theme: Massage"]),
            *_many(3, "Massage Table", [], start=12),
            *_many(20, "Garden Walk", []),
        )

        result = suggestions.suggest_title_patterns(videos, ["01: Theme: Massage"], {}, min_members=5)

        patterns = {s.pattern: s for s in result["01: Theme: Massage"]}
        assert list(patterns) == ["massage"]
        assert len(patterns["massage"].new_videos) == 3

    def test_drops_a_pattern_whose_new_matches_are_mostly_other_words(self) -> None:
        videos = _videos(
            *_many(30, "Red dress", ["01: Theme: Colour"]),
            *_many(3, "Red dress", [], start=30),
            *[(f"Writer {i} - Redemption song {i}", [f"Writer {i}"], []) for i in range(3)],
        )

        result = suggestions.suggest_title_patterns(videos, ["01: Theme: Colour"], {}, min_members=5)

        patterns = [pattern for s in result["01: Theme: Colour"] for pattern in (s.pattern, *s.alternates)]
        assert "dress" in patterns
        assert "red" not in patterns

    def test_attribute_collections_only_get_name_variants(self) -> None:
        videos = _videos(
            *_many(12, "Birthday Party", ["01: Attributes: Freckles"]),
            *_many(3, "Birthday Party", [], start=12),
        )

        result = suggestions.suggest_title_patterns(videos, ["01: Attributes: Freckles"], {}, min_members=5)

        assert result == {}

    def test_skips_patterns_already_covered_by_a_rule(self) -> None:
        videos = _videos(*_many(10, "Massage Table", ["01: Theme: Massage"]), *_many(3, "Massage Table", [], start=10))

        result = suggestions.suggest_title_patterns(
            videos, ["01: Theme: Massage"], {"01: Theme: Massage": ["massage", "table", "number"]}, min_members=5
        )

        assert result == {}

    def test_does_not_count_videos_the_rule_would_exclude(self) -> None:
        videos = _videos(
            *_many(30, "Alone time", [SOLO]),
            *_many(3, "Alone time", [MF], start=30),
        )

        result = suggestions.suggest_title_patterns(
            videos, [SOLO], {}, exclusions={SOLO: (frozenset(), ("01: Composition:",))}, min_members=5
        )

        assert result == {}

    def test_never_suggests_a_writer_name(self) -> None:
        videos = _videos(
            *[
                (f"Writer {i % 5} - Velvet Quartz show {i}", ["Velvet Quartz", f"Writer {i % 5}"], ["01: Theme: X"])
                for i in range(10)
            ],
            ("Other - Velvet Quartz show", ["Velvet Quartz"], []),
            ("Other - Velvet Quartz show again", ["Velvet Quartz"], []),
        )

        result = suggestions.suggest_title_patterns(videos, ["01: Theme: X"], {}, min_members=5)

        assert not any("velvet" in s.pattern or "quartz" in s.pattern for s in result.get("01: Theme: X", []))


class TestTitleCheckExpansion:
    def test_reads_current_terms_from_the_smart_filter(self) -> None:
        uri = "server://x/all?type=1&title=Orgy&or=1&title=girl%2Fgirl&and=1&collection=1"

        assert suggestions.title_filter_terms(uri) == ["orgy", "girl/girl"]

    def test_learns_a_term_from_classified_videos(self) -> None:
        videos = _videos(
            *_many(12, "Threeway Fun", ["01: Composition: FFM"]),
            *_many(2, "Threeway Fun", [], start=12),
        )

        result = suggestions.suggest_title_check_terms(videos, ["orgy"])

        learned = {term.term: term for term in result.learned}
        assert "threeway" in learned
        assert learned["threeway"].composition == "FFM"
        assert len(learned["threeway"].new_videos) == 2

    def test_composition_words_show_how_classified_videos_use_them(self) -> None:
        videos = _videos(
            *_many(3, "Girls night", ["01: Composition: FF Only"]),
            *_many(1, "Girls night", [], start=3),
        )

        hit = next(h for h in suggestions.suggest_title_check_terms(videos, []).synonyms if h.term == "girls")

        assert (hit.composition, hit.share, hit.classified) == ("FF Only", 1.0, 3)


class TestSuggestCommand:
    def test_writes_a_report_without_contacting_plex(self, tmp_path: Path) -> None:
        reference = tmp_path / "reference"
        reference.mkdir()
        (reference / "writers_trans_mtf.txt").write_text("Listed Star\n", encoding="utf-8")
        (reference / "writers_redhead.txt").write_text("Red One\n", encoding="utf-8")
        rules = tmp_path / "rules.sh"
        rules.write_text('"$PLEXADM" collection add-search "01: Prop: Oil" "oil"\n', encoding="utf-8")
        export = tmp_path / "export.json"
        write_catalog(
            {
                "schema_version": 1,
                "generated_at": "2027-01-01T00:00:00+00:00",
                "collections": [
                    {"title": RED, "smart": False, "filter_uri": None, "rating_key": 1},
                    {"title": "70: Single Writer without Composition", "smart": True, "filter_uri": "x?title=a"},
                ],
                "videos": [
                    {
                        "rating_key": 7,
                        "title": "New Redhead - Title | with pipe",
                        "studio": None,
                        "writers": [{"id": 1, "name": "New Redhead"}],
                        "collections": [{"id": 2, "title": RED}],
                    }
                ],
            },
            export,
        )
        output = tmp_path / "report.md"

        with patch("plexadm.cli.build_context", side_effect=AssertionError("suggest must not contact Plex")):
            code = cli.main(
                [
                    "catalog",
                    "suggest",
                    "--input",
                    str(export),
                    "--output",
                    str(output),
                    "--reference-dir",
                    str(reference),
                    "--title-rules",
                    str(rules),
                ]
            )

        assert code == 0
        report = output.read_text(encoding="utf-8")
        assert "New Redhead" in report
        assert "Title \\| with pipe" in report
        assert "smart collection" in report
        assert (
            "`70: Multi Writer without Composition` does not exist yet. "
            "`collection sync-multi-writer-no-composition` keeps it current." in report
        )

    def test_fails_when_a_reference_file_is_missing(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        export = tmp_path / "export.json"
        write_catalog({"schema_version": 1, "generated_at": "x", "collections": [], "videos": []}, export)

        code = cli.main(["catalog", "suggest", "--input", str(export), "--reference-dir", str(tmp_path / "none")])

        assert code == 1
        assert "writers_trans_mtf.txt" in capsys.readouterr().out


def _reference_files(directory: Path) -> Path:
    directory.mkdir()
    for name in ("writers_trans_mtf.txt", "writers_redhead.txt"):
        (directory / name).write_text("", encoding="utf-8")
    return directory


class TestReferenceDirectories:
    def test_reads_installed_reference_files_outside_a_checkout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed = _reference_files(tmp_path / "share")
        monkeypatch.delenv("PLEXADM_REFERENCE_DIR", raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(cli, "CHECKOUT_REFERENCE_DIR", tmp_path / "no-checkout")
        monkeypatch.setattr(cli, "INSTALLED_REFERENCE_DIR", installed)

        assert cli._reference_dir() == installed
        assert cli._output_dir() == Path("reference")

    def test_an_output_only_directory_does_not_hide_the_writer_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed = _reference_files(tmp_path / "share")
        (tmp_path / "reference").mkdir()
        (tmp_path / "reference" / "library_export.json").write_text("{}", encoding="utf-8")
        monkeypatch.delenv("PLEXADM_REFERENCE_DIR", raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(cli, "CHECKOUT_REFERENCE_DIR", tmp_path / "no-checkout")
        monkeypatch.setattr(cli, "INSTALLED_REFERENCE_DIR", installed)

        assert cli._reference_dir() == installed
        assert cli._output_dir() == Path("reference")

    def test_environment_variable_wins(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PLEXADM_REFERENCE_DIR", str(tmp_path))

        assert cli._reference_dir() == tmp_path
        assert cli._output_dir() == tmp_path


class TestNewReportFile:
    def test_never_overwrites_a_report_from_the_same_second(self, tmp_path: Path) -> None:
        first = cli._write_new_file(tmp_path / "report.md", "one")
        second = cli._write_new_file(tmp_path / "report.md", "two")

        assert (first.name, second.name) == ("report.md", "report-2.md")
        assert first.read_text(encoding="utf-8") == "one"
        assert second.read_text(encoding="utf-8") == "two"
