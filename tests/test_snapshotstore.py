"""The SnapshotStore contract: behaviour every store must share.

Each test takes the `store` fixture, so it runs once per store in
`conftest.STORE_FACTORIES`. Format-specific tests go in that store's own file
(e.g. test_jsonstore.py).
"""

import pytest

from tests.helpers import make_snapshot
from timevault.errors import AmbiguousIdError
from timevault.snapshotstore import SnapshotStore


def test_new_store_is_empty(store: SnapshotStore):
    assert store.list_snapshots() == []
    assert store.latest() is None


class TestSaveAndGet:
    def test_get_by_full_id(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.get(snapshot.id) == snapshot

    def test_get_by_prefix(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.get(snapshot.id[:8]) == snapshot

    def test_round_trip_keeps_every_field(self, store: SnapshotStore):
        snapshot = make_snapshot(
            {"a.txt": "1" * 64, "sub/b.txt": "2" * 64}, message="m"
        )
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert loaded.id == snapshot.id
        assert loaded.created_at == snapshot.created_at
        assert dict(loaded.entries) == dict(snapshot.entries)
        assert loaded.message == "m"

    @pytest.mark.parametrize(
        "message", [None, "", "multi\nline", "ünïcødé ✓", '"quotes"']
    )
    def test_round_trip_message(self, store: SnapshotStore, message: str | None):
        snapshot = make_snapshot(message=message)
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert loaded.message == message

    def test_round_trip_empty_snapshot(self, store: SnapshotStore):
        snapshot = make_snapshot({})
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert len(loaded.entries) == 0

    def test_round_trip_unusual_paths(self, store: SnapshotStore):
        entries = {
            "with space.txt": "1" * 64,
            "ünï/cødé.txt": "2" * 64,
            ".hidden": "3" * 64,
        }
        snapshot = make_snapshot(entries)
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert dict(loaded.entries) == entries

    def test_loaded_entries_are_read_only(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        with pytest.raises(TypeError):
            loaded.entries["x"] = "y"  # pyright: ignore[reportIndexIssue]

    def test_get_unknown_id_returns_none(self, store: SnapshotStore):
        store.save(make_snapshot())
        assert store.get("deadbeef") is None

    def test_get_on_empty_store_returns_none(self, store: SnapshotStore):
        assert store.get("deadbeef") is None

    def test_get_picks_the_right_snapshot(self, store: SnapshotStore):
        first = make_snapshot()
        second = make_snapshot()
        store.save(first)
        store.save(second)

        assert store.get(first.id) == first
        assert store.get(second.id) == second

    def test_saving_twice_keeps_one_copy(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        store.save(snapshot)
        assert store.list_snapshots() == [snapshot]


def test_ambiguous_prefix_raises(store: SnapshotStore):
    # Search for two snapshots whose ids share a first character.
    by_first_char: dict[str, list[str]] = {}
    for _ in range(40):
        snapshot = make_snapshot()
        store.save(snapshot)
        by_first_char.setdefault(snapshot.id[0], []).append(snapshot.id)

    shared = next(c for c, ids in by_first_char.items() if len(ids) > 1)

    with pytest.raises(AmbiguousIdError):
        _ = store.get(shared)


class TestList:
    def test_sorted_oldest_first_regardless_of_save_order(self, store: SnapshotStore):
        old, mid, new = make_snapshot(), make_snapshot(), make_snapshot()
        for snapshot in (mid, new, old):
            store.save(snapshot)

        assert store.list_snapshots() == [old, mid, new]

    def test_lists_every_snapshot(self, store: SnapshotStore):
        snapshots = [make_snapshot() for _ in range(5)]
        for snapshot in snapshots:
            store.save(snapshot)

        assert len(store.list_snapshots()) == 5

    def test_lists_snapshots_with_no_files(self, store: SnapshotStore):
        empty, full = make_snapshot({}), make_snapshot()
        store.save(empty)
        store.save(full)

        assert store.list_snapshots() == [empty, full]


class TestLatest:
    def test_only_snapshot_is_latest(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.latest() == snapshot

    def test_latest_is_the_last_saved(self, store: SnapshotStore):
        for _ in range(3):
            store.save(make_snapshot())

        newest = make_snapshot()
        store.save(newest)

        assert store.latest() == newest
