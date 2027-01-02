"""Run the real shell scripts against a fake `plexadm` that only records its arguments."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LESBIAN = "01: Activity: Lesbian"


def _invoke(
    script: str, tmp_path: Path, *args: str, dry_run: bool = True, failing: str | None = None, failing_from: int = 1
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    log = tmp_path / "calls.log"
    log.unlink(missing_ok=True)
    fake = tmp_path / "plexadm"
    # One line per call, arguments separated by the unit separator so spaces survive.
    body = f"(IFS=$'\\x1f'; echo \"$*\") >> {shlex.quote(str(log))}\n"
    if failing:
        # Fail the `collection` subcommand `failing`, from its `failing_from`th call on.
        seen = shlex.quote(str(tmp_path / "seen"))
        Path(tmp_path / "seen").unlink(missing_ok=True)
        body += (
            f'[ "$2" = {shlex.quote(failing)} ] || exit 0\n'
            f"echo x >> {seen}\n"
            f'[ "$(wc -l < {seen})" -ge {failing_from} ] || exit 0\n'
            'echo "the command error naming the videos"\nexit 1\n'
        )
    fake.write_text(f"#!/bin/bash\n{body}")
    fake.chmod(0o755)
    # A fake `sleep` on PATH records the wait in the same log instead of performing it.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    fake_sleep = fake_bin / "sleep"
    fake_sleep.write_text(f"#!/bin/bash\n(IFS=$'\\x1f'; echo \"sleep$IFS$*\") >> {shlex.quote(str(log))}\n")
    fake_sleep.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "PLEXADM": str(fake),
        "PLEXADM_DRY_RUN": "1" if dry_run else "0",
        "PLEXADM_REFERENCE_DIR": str(tmp_path),
    }
    # Run the script itself rather than `bash script`, so its own shebang flags (-x) apply.
    result = subprocess.run(
        [str(SCRIPTS / script), *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, [line.split("\x1f") for line in calls]


def _run(script: str, tmp_path: Path, *args: str, dry_run: bool = True) -> list[list[str]]:
    result, calls = _invoke(script, tmp_path, *args, dry_run=dry_run)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, result.args, stderr=result.stdout)
    return calls


def _copy(source: str, target: str) -> list[str]:
    return ["collection", "copy", f"01: Composition: {source}", target]


def test_lesbian_is_copied_from_every_female_only_composition(tmp_path: Path) -> None:
    calls = _run("copy_collections.sh", tmp_path)

    for source in ("FF Only", "FFF+", "Female Only"):
        assert _copy(source, LESBIAN) in calls
    female_only = "01: Composition: Female Only"
    assert calls.index(_copy("FFF+", female_only)) < calls.index(_copy("Female Only", LESBIAN))
    assert calls.index(_copy("FF Only", female_only)) < calls.index(_copy("Female Only", LESBIAN))


@pytest.mark.parametrize("studio", ["Sensual Love", "Slayed"])
def test_all_female_studios_copy_to_lesbian_and_female_only(tmp_path: Path, studio: str) -> None:
    calls = _run("copy_collections.sh", tmp_path)

    targets = [call[3] for call in calls if call[:3] == ["collection", "copy-studio", studio]]
    assert targets == [LESBIAN, "01: Composition: Female Only"]


def test_angels_love_is_tagged_from_its_writer_count_not_as_ffm(tmp_path: Path) -> None:
    calls = _run("copy_collections.sh", tmp_path)

    assert ["collection", "add-studio-headcount", "Angels Love"] in calls
    assert not [call for call in calls if call[:3] == ["collection", "copy-studio", "Angels Love"]]


@pytest.mark.parametrize(
    ("script", "failing_from"), [("copy_collections.sh", 1), ("mass_process.sh", 1), ("mass_process.sh", 2)]
)
def test_a_failed_headcount_step_stops_the_run_with_its_error_last(
    tmp_path: Path, script: str, failing_from: int
) -> None:
    result, calls = _invoke(script, tmp_path, failing="add-studio-headcount", failing_from=failing_from)

    assert result.returncode == 1
    assert calls[-1] == ["collection", "add-studio-headcount", "Angels Love"]
    assert calls.count(calls[-1]) == failing_from
    assert result.stdout.rstrip().splitlines()[-1] == "the command error naming the videos"


def test_other_failures_in_copy_collections_do_not_stop_mass_process(tmp_path: Path) -> None:
    expected = _run("mass_process.sh", tmp_path)

    result, calls = _invoke("mass_process.sh", tmp_path, failing="copy-studio")

    assert result.returncode == 0
    assert len(calls) == len(expected)


def test_title_tagging_treats_lesbian_as_an_activity(tmp_path: Path) -> None:
    calls = _run("set_tags_based_on_title.sh", tmp_path)

    assert ["collection", "add-search", LESBIAN, " gg ", "Lesbian"] in calls
    solo = [call for call in calls if call[2] == "01: Composition: Solo"]
    assert len(solo) == 1
    assert solo[0][3:5] == ["herself", "myself"]
    # Lesbian is no longer covered by the composition prefix, so it is excluded by name.
    assert solo[0][solo[0].index("--exclude-collection") + 1] == LESBIAN


def test_title_tagging_aggregates_repeated_patterns_by_collection(tmp_path: Path) -> None:
    calls = _run("set_tags_based_on_title.sh", tmp_path)

    fauxcest = [call for call in calls if call[2] == "01: Theme: Fauxcest"]
    assert len(fauxcest) == 1
    assert fauxcest[0][3:] == [
        "daddy",
        "step brother",
        "step dad",
        "step daughter",
        "step mom",
        "step sis",
        "step-brother",
        "step-dad",
        "step-daughter",
        "step-mom",
        "step-sis",
        "stepbrother",
        "stepdad",
        "stepdaughter",
        "stepmom",
        "stepsis",
    ]
    assert len([call for call in calls if call[1] == "add-search"]) == 30


@pytest.mark.parametrize("source", ["FF Only", "FFF+"])
def test_mass_process_copies_into_female_only_after_backfill_and_before_reviews(tmp_path: Path, source: str) -> None:
    calls = _run("mass_process.sh", tmp_path)

    female_only_copy = _copy(source, "01: Composition: Female Only")
    copies = [index for index, call in enumerate(calls) if call == female_only_copy]
    backfill = next(index for index, call in enumerate(calls) if call[:2] == ["stash", "backfill-tags"])
    reconcile = next(index for index, call in enumerate(calls) if call[:2] == ["stash", "reconcile"])
    # Once before reconcile so Stash sees the copies, and again for anything the backfill added.
    assert copies[0] < reconcile < backfill < copies[-1]
    for review in ("sync-cumshot-absent", "sync-comp-conflicts", "sync-fff-orgy-review"):
        assert copies[-1] < calls.index(["collection", review])
    assert ["collection", "create-comp-reviews"] not in calls


def test_mass_process_no_stash_skips_only_the_stash_work(tmp_path: Path) -> None:
    def run(script: str, *args: str) -> list[list[str]]:
        # Same directory each time so reference paths in the calls match; only the log is reset.
        (tmp_path / "calls.log").unlink(missing_ok=True)
        return _run(script, tmp_path, *args)

    default = run("mass_process.sh")
    no_stash = run("mass_process.sh", "--no-stash")
    copies = run("copy_collections.sh")

    assert [call[:2] for call in default if call[0] == "stash"] == [["stash", "reconcile"], ["stash", "backfill-tags"]]
    assert default[-1] == ["inventory", "snapshot"]

    # Expected: the default run, minus the Stash commands and the post-backfill re-copy.
    expected = [call for call in default if call[0] != "stash"]
    first_copy = next(i for i, call in enumerate(expected) if call == copies[0])
    second_copy = next(i for i in range(first_copy + 1, len(expected)) if expected[i] == copies[0])
    assert expected[second_copy : second_copy + len(copies)] == copies
    del expected[second_copy : second_copy + len(copies)]
    expected[-1] = ["inventory", "snapshot", "--no-stash-ids"]

    assert no_stash == expected


@pytest.mark.parametrize("args", [("--nostash",), ("--no-stash", "extra"), ("",)])
def test_mass_process_rejects_unknown_arguments_before_doing_anything(tmp_path: Path, args: tuple[str, ...]) -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        _run("mass_process.sh", tmp_path, *args)

    assert error.value.returncode == 2
    assert "Usage: mass_process.sh [--no-stash] [--sleep SECONDS]" in error.value.stderr
    assert not (tmp_path / "calls.log").exists()


@pytest.mark.parametrize(
    ("args", "seconds", "stash"),
    [
        ((), "300", True),
        (("--sleep", "0"), "0", True),
        (("--sleep", "42"), "42", True),
        (("--sleep=42",), "42", True),
        (("--no-stash", "--sleep", "7"), "7", False),
        (("--sleep", "7", "--no-stash"), "7", False),
    ],
)
def test_mass_process_waits_after_the_library_scan(
    tmp_path: Path, args: tuple[str, ...], seconds: str, stash: bool
) -> None:
    calls = _run("mass_process.sh", tmp_path, *args, dry_run=False)

    assert calls[:2] == [["library", "scan"], ["sleep", seconds]]
    assert [call for call in calls if call[0] == "sleep"] == [["sleep", seconds]]
    assert any(call[0] == "stash" for call in calls) is stash


def test_mass_process_dry_run_does_not_wait_even_with_sleep(tmp_path: Path) -> None:
    calls = _run("mass_process.sh", tmp_path, "--sleep", "7")

    assert not [call for call in calls if call[0] == "sleep"]


@pytest.mark.parametrize(
    "args",
    [
        ("--sleep",),
        ("--sleep", ""),
        ("--sleep=",),
        ("--sleep", "abc"),
        ("--sleep", "-1"),
        ("--sleep", "1.5"),
        ("--sleep", "5m"),
        ("--sleep", "--no-stash"),
        ("--no-stash", "--sleep"),
    ],
)
def test_mass_process_rejects_bad_sleep_values_before_doing_anything(tmp_path: Path, args: tuple[str, ...]) -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        _run("mass_process.sh", tmp_path, *args, dry_run=False)

    assert error.value.returncode == 2
    assert "--sleep needs a whole number of seconds" in error.value.stderr
    assert not (tmp_path / "calls.log").exists()


def test_mass_process_keeps_the_single_writer_and_redhead_exclusive_collections(tmp_path: Path) -> None:
    calls = _run("mass_process.sh", tmp_path)

    exclusive = [
        "collection",
        "add-exclusive-writers",
        "01: Theme: Redhead Exclusive",
        f"{tmp_path}/writers_redhead.txt",
        "--hair-color",
        "Red",
    ]
    single = ["collection", "sync-single-writer-no-composition"]
    assert calls.count(exclusive) == 1
    # Compositions added by the Stash backfill must be in place before the review is synced.
    backfill = next(index for index, call in enumerate(calls) if call[:2] == ["stash", "backfill-tags"])
    assert calls.index(single) > backfill
    # It only ever adds, so every step that can tag a hair color has to have run already.
    assert calls.index(exclusive) > backfill


@pytest.mark.parametrize("args", [(), ("--no-stash",)])
@pytest.mark.parametrize("dry_run", [False, True])
def test_mass_process_syncs_the_multi_writer_collection_next_to_the_single_writer_one(
    tmp_path: Path, args: tuple[str, ...], dry_run: bool
) -> None:
    calls = _run("mass_process.sh", tmp_path, *args, dry_run=dry_run)

    single = ["collection", "sync-single-writer-no-composition"]
    multi = ["collection", "sync-multi-writer-no-composition"]
    assert calls.count(multi) == 1
    assert calls.index(multi) == calls.index(single) + 1
