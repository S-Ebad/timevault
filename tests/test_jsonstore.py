"""JSON-specific behaviour: file layout, the LATEST file and its rebuild fallback."""

import json
from pathlib import Path

import orjson
import pytest

from tests.helpers import make_snapshot
from timevault.jsonstore import JsonSnapshotStore


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "tmp").mkdir()
    return tmp_path


@pytest.fixture
def json_store(root: Path) -> JsonSnapshotStore:
    return JsonSnapshotStore(root, root / "tmp")


def test_creates_snapshots_folder(root: Path):
    _ = JsonSnapshotStore(root, root / "tmp")
    assert (root / "snapshots").is_dir()


def test_opening_twice_is_fine(root: Path):
    _ = JsonSnapshotStore(root, root / "tmp")
    _ = JsonSnapshotStore(root, root / "tmp")


class TestSave:
    def test_writes_id_dot_json(self, root: Path, json_store: JsonSnapshotStore):
        snapshot = make_snapshot()
        json_store.save(snapshot)
        assert (root / "snapshots" / f"{snapshot.id}.json").is_file()

    def test_file_holds_snapshot_data(self, root: Path, json_store: JsonSnapshotStore):
        snapshot = make_snapshot(message="m")
        json_store.save(snapshot)

        raw = (root / "snapshots" / f"{snapshot.id}.json").read_bytes()

        assert orjson.loads(raw) == snapshot.to_data()

    def test_writes_latest(self, root: Path, json_store: JsonSnapshotStore):
        snapshot = make_snapshot()
        json_store.save(snapshot)
        assert (root / "LATEST").read_text(encoding="utf-8") == snapshot.id

    def test_leaves_no_temp_files(self, root: Path, json_store: JsonSnapshotStore):
        json_store.save(make_snapshot())
        assert list((root / "tmp").iterdir()) == []


class TestLatestFallback:
    def test_missing_latest_is_rebuilt(self, root: Path, json_store: JsonSnapshotStore):
        old, new = make_snapshot(), make_snapshot()
        json_store.save(old)
        json_store.save(new)
        (root / "LATEST").unlink()

        assert json_store.latest() == new
        assert (root / "LATEST").read_text(encoding="utf-8") == new.id

    def test_stale_latest_is_rebuilt(self, root: Path, json_store: JsonSnapshotStore):
        snapshot = make_snapshot()
        json_store.save(snapshot)
        _ = (root / "LATEST").write_text(
            "f" * 64, encoding="utf-8"
        )  # points at a snapshot that doesn't exist

        assert json_store.latest() == snapshot
        assert (root / "LATEST").read_text(encoding="utf-8") == snapshot.id

    def test_stale_latest_with_no_snapshots_is_deleted(
        self, root: Path, json_store: JsonSnapshotStore
    ):
        _ = (root / "LATEST").write_text("f" * 64, encoding="utf-8")

        assert json_store.latest() is None
        assert not (root / "LATEST").exists()

    def test_latest_with_trailing_newline(
        self, root: Path, json_store: JsonSnapshotStore
    ):
        snapshot = make_snapshot()
        json_store.save(snapshot)
        _ = (root / "LATEST").write_text(
            snapshot.id + "\n", encoding="utf-8"
        )  # e.g. edited by hand

        assert json_store.latest() == snapshot

    def test_rebuild_picks_newest_by_created_at(
        self, root: Path, json_store: JsonSnapshotStore
    ):
        old, new = make_snapshot(), make_snapshot()
        json_store.save(new)
        json_store.save(old)  # saved last, but older
        (root / "LATEST").unlink()

        assert json_store.latest() == new


def test_reads_compact_json_from_older_versions(
    root: Path, json_store: JsonSnapshotStore
):
    # Before JsonSnapshotStore, snapshots were written by the json module without indentation.
    snapshot = make_snapshot({"a.txt": "1" * 64}, message="old")
    path = root / "snapshots" / f"{snapshot.id}.json"
    _ = path.write_text(
        json.dumps(snapshot.to_data(), separators=(",", ":")), encoding="utf-8"
    )

    assert json_store.get(snapshot.id) == snapshot
    assert json_store.list_snapshots() == [snapshot]
