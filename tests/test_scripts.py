"""Run the real shell scripts against a fake `plexadm` that only records its arguments."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LESBIAN = "01: Activity: Lesbian"


def _run(script: str, tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    fake = tmp_path / "plexadm"
    # One line per call, arguments separated by the unit separator so spaces survive.
    fake.write_text(f"#!/bin/bash\n(IFS=$'\\x1f'; echo \"$*\") >> {shlex.quote(str(log))}\n")
    fake.chmod(0o755)
    env = {
        **os.environ,
        "PLEXADM": str(fake),
        "PLEXADM_DRY_RUN": "1",
        "PLEXADM_REFERENCE_DIR": str(tmp_path),
    }
    subprocess.run(["bash", str(SCRIPTS / script)], check=True, env=env, capture_output=True, timeout=60)
    return [line.split("\x1f") for line in log.read_text().splitlines()]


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


def test_title_tagging_treats_lesbian_as_an_activity(tmp_path: Path) -> None:
    calls = _run("set_tags_based_on_title.sh", tmp_path)

    assert ["collection", "add-search", LESBIAN, " gg "] in calls
    assert ["collection", "add-search", LESBIAN, "Lesbian"] in calls
    solo = [call for call in calls if call[2] == "01: Composition: Solo"]
    assert len(solo) == 2
    for call in solo:
        # Lesbian is no longer covered by the composition prefix, so it is excluded by name.
        assert call[call.index("--exclude-collection") + 1] == LESBIAN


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
