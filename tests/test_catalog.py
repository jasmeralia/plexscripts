from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from plexadm import cli
from plexadm.catalog import build_catalog, load_catalog, write_catalog

VIDEO_XML = {
    "11": """
        <Video ratingKey="11" guid="plex://movie/a" title="Writer One - Alpha" studio="Studio" addedAt="1700000000"
               duration="60000" userRating="8.0">
          <Media><Part file="/media/b.mp4"/><Part file="/media/a.mp4"/></Media>
          <Writer id="501" tag="Writer One"/>
          <Writer id="502" tag="Writer Two"/>
          <Collection id="900" guid="collection://red" tag="01: Hair: Red"/>
          <Collection id="901" tag="01: Composition: Solo"/>
        </Video>
    """,
    "12": '<Video ratingKey="12" title="Writer One - Beta" titleSort="Beta"><Writer id="501" tag="Writer One"/></Video>',
}


class FakeServer:
    machineIdentifier = "machine"

    def __init__(self, videos: dict[str, str]):
        self.videos = videos
        self.queries: list[str] = []

    def query(self, path: str) -> ET.Element:
        self.queries.append(path)
        root = ET.Element("MediaContainer")
        for key in path.rsplit("/", 1)[1].split(","):
            if key in self.videos:
                root.append(ET.fromstring(self.videos[key].strip()))
        return root


def _collection(rating_key: int, title: str, **extra: Any) -> SimpleNamespace:
    values: dict[str, Any] = {"ratingKey": rating_key, "title": title, "smart": False, "childCount": 1, "guid": None}
    values.update(extra)
    return SimpleNamespace(**values)


def _ctx(videos: dict[str, str], *, listed: list[str] | None = None) -> Any:
    section = SimpleNamespace(
        key=17,
        title="Scenes",
        all=lambda: [SimpleNamespace(ratingKey=int(key)) for key in (listed or videos)],
        collections=lambda: [
            _collection(1000, "01: Hair: Red", guid="collection://red"),
            _collection(1001, "01: Composition: Solo"),
            _collection(1002, "00A: Smart", smart=True, childCount=5, content="server://x?collection=900"),
            _collection(1003, "01: Prop: Empty", childCount=0),
        ],
        listFilterChoices=lambda field: [
            SimpleNamespace(key="900", title="01: Hair: Red"),
            SimpleNamespace(key="901", title="01: Composition: Solo"),
            SimpleNamespace(key="903", title="01: Prop: Empty"),
        ],
    )
    return SimpleNamespace(server=FakeServer(videos), section=section)


class TestBuildCatalog:
    def test_records_videos_with_writer_and_collection_ids(self) -> None:
        catalog = build_catalog(_ctx(VIDEO_XML))

        first = catalog["videos"][0]
        assert first["rating_key"] == 11
        assert first["title_sort"] == "Writer One - Alpha"
        assert first["studio"] == "Studio"
        assert first["duration_ms"] == 60000
        assert first["added_at"] == "2023-11-14T22:13:20+00:00"
        assert first["file_paths"] == ["/media/a.mp4", "/media/b.mp4"]
        assert first["writers"] == [{"id": 501, "name": "Writer One"}, {"id": 502, "name": "Writer Two"}]
        assert first["collections"] == [
            {"id": 901, "rating_key": 1001, "title": "01: Composition: Solo"},
            {"id": 900, "rating_key": 1000, "title": "01: Hair: Red"},
        ]
        second = catalog["videos"][1]
        assert second["title_sort"] == "Beta"
        assert second["studio"] is None
        assert second["collections"] == []

    def test_records_every_collection_including_smart_and_empty_ones(self) -> None:
        catalog = build_catalog(_ctx(VIDEO_XML))

        by_title = {entry["title"]: entry for entry in catalog["collections"]}
        assert by_title["01: Hair: Red"] == {
            "rating_key": 1000,
            "tag_id": 900,
            "title": "01: Hair: Red",
            "smart": False,
            "item_count": 1,
            "filter_uri": None,
        }
        assert by_title["00A: Smart"]["smart"] is True
        assert by_title["00A: Smart"]["tag_id"] is None
        assert by_title["00A: Smart"]["filter_uri"] == "server://x?collection=900"
        assert by_title["01: Prop: Empty"]["tag_id"] == 903

    def test_records_a_writer_index_with_video_counts(self) -> None:
        catalog = build_catalog(_ctx(VIDEO_XML))

        assert catalog["writers"] == [
            {"id": 501, "name": "Writer One", "video_count": 2},
            {"id": 502, "name": "Writer Two", "video_count": 1},
        ]
        assert catalog["section"] == {"key": 17, "title": "Scenes", "machine_identifier": "machine"}

    def test_fetches_metadata_in_batches(self) -> None:
        ctx = _ctx(VIDEO_XML)

        build_catalog(ctx, batch_size=1)

        assert ctx.server.queries == ["/library/metadata/11", "/library/metadata/12"]

    def test_fails_rather_than_exporting_an_incomplete_library(self) -> None:
        ctx = _ctx(VIDEO_XML, listed=["11", "99"])

        with pytest.raises(ValueError, match="99"):
            build_catalog(ctx)


class TestCatalogFiles:
    def test_round_trips_through_disk(self, tmp_path: Path) -> None:
        path = tmp_path / "nested" / "export.json"
        catalog = build_catalog(_ctx(VIDEO_XML))

        write_catalog(catalog, path)

        assert load_catalog(path) == catalog
        assert list(path.parent.iterdir()) == [path]

    def test_uses_its_own_temporary_file(self, tmp_path: Path) -> None:
        # Another export's half-written file must not be truncated or renamed into place.
        path = tmp_path / "out" / "export.json"
        path.parent.mkdir()
        other = path.with_name("export.json.partial")
        other.write_text("another run", encoding="utf-8")

        write_catalog(build_catalog(_ctx(VIDEO_XML)), path)

        assert other.read_text(encoding="utf-8") == "another run"
        assert sorted(entry.name for entry in path.parent.iterdir()) == ["export.json", "export.json.partial"]

    def test_removes_the_temporary_file_when_writing_fails(self, tmp_path: Path) -> None:
        with pytest.raises(TypeError):
            write_catalog({"videos": object()}, tmp_path / "out" / "export.json")

        assert list((tmp_path / "out").iterdir()) == []

    def test_rejects_an_unknown_schema_version(self, tmp_path: Path) -> None:
        path = tmp_path / "export.json"
        path.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")

        with pytest.raises(ValueError, match="schema"):
            load_catalog(path)


class TestCatalogExportCommand:
    def test_writes_the_export(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        output = tmp_path / "export.json"

        with patch("plexadm.cli.build_context", return_value=_ctx(VIDEO_XML)):
            assert cli.main(["catalog", "export", "--output", str(output)]) == 0

        assert len(load_catalog(output)["videos"]) == 2
        assert "2 videos" in capsys.readouterr().out
