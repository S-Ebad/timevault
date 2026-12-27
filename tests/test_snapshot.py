"""Tests for Snapshot: creation, immutability, serialisation, id checking and display."""

import dataclasses
import re
from datetime import UTC, datetime, timedelta

import pytest

from tests.helpers import entry, make_snapshot
from timevault.errors import InvalidSnapshotError
from timevault.snapshot import Snapshot

HASH = "0" * 64
ENTRY = entry(HASH)


class TestCreate:
    def test_id_is_64_lowercase_hex(self):
        snapshot = Snapshot.create({"a.txt": ENTRY})
        assert re.fullmatch(r"[0-9a-f]{64}", snapshot.id)

    def test_created_at_can_be_given(self):
        when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        assert Snapshot.create({}, created_at=when).created_at == when

    def test_created_at_is_now_in_utc(self):
        before = datetime.now(UTC)
        snapshot = Snapshot.create({})
        after = datetime.now(UTC)

        assert snapshot.created_at.tzinfo == UTC
        assert before <= snapshot.created_at <= after

    def test_keeps_message(self):
        assert Snapshot.create({}, message="hi").message == "hi"

    def test_message_defaults_to_none(self):
        assert Snapshot.create({}).message is None

    def test_empty_entries_allowed(self):
        assert len(Snapshot.create({}).entries) == 0

    def test_entries_are_a_copy(self):
        entries = {"a.txt": ENTRY}
        snapshot = Snapshot.create(entries)

        entries["b.txt"] = ENTRY  # changing the caller's dict afterwards...

        assert "b.txt" not in snapshot.entries  # ...doesn't change the snapshot

    def test_same_entries_at_different_times_get_different_ids(self):
        first = Snapshot.create({"a.txt": ENTRY})
        second = Snapshot.create({"a.txt": ENTRY})

        assert first.created_at != second.created_at
        assert first.id != second.id


class TestImmutable:
    def test_fields_cannot_be_reassigned(self):
        snapshot = Snapshot.create({})
        with pytest.raises(dataclasses.FrozenInstanceError):
            snapshot.message = "changed"  # pyright: ignore[reportAttributeAccessIssue]

    def test_entries_cannot_be_modified(self):
        snapshot = Snapshot.create({"a.txt": ENTRY})
        with pytest.raises(TypeError):
            snapshot.entries["b.txt"] = ENTRY  # pyright: ignore[reportIndexIssue]

    def test_is_hashable(self):
        snapshot = make_snapshot()
        assert snapshot in {snapshot}


class TestData:
    def test_contains_every_field(self):
        snapshot = make_snapshot({"a.txt": HASH}, message="m")

        assert snapshot.to_data() == {
            "id": snapshot.id,
            "created_at": snapshot.created_at.isoformat(),
            "entries": {
                "a.txt": {"hash": HASH, "size": 0, "mtime_ns": 0, "mode": 0o644}
            },
            "message": "m",
        }

    def test_entries_is_a_plain_dict(self):
        # MappingProxyType can't be serialised by json
        assert type(make_snapshot().to_data()["entries"]) is dict

    def test_created_at_round_trips(self):
        snapshot = make_snapshot()
        assert (
            datetime.fromisoformat(snapshot.to_data()["created_at"])
            == snapshot.created_at
        )


class TestFromData:
    """from_data accepts data only if its id matches the contents. That makes it
    the public way to test the id: change one field of `to_data()` (the id stays
    the same), expect rejection."""

    def test_round_trip(self):
        snapshot = make_snapshot({"a.txt": HASH, "sub/b.txt": "1" * 64}, message="m")
        assert Snapshot.from_data(snapshot.to_data()) == snapshot

    @pytest.mark.parametrize("message", [None, "", "multi\nline", "ünïcødé ✓"])
    def test_round_trip_message(self, message: str | None):
        snapshot = make_snapshot(message=message)
        assert Snapshot.from_data(snapshot.to_data()).message == message

    def test_round_trip_empty_snapshot(self):
        snapshot = make_snapshot({})
        assert Snapshot.from_data(snapshot.to_data()) == snapshot

    def test_same_data_same_id_every_time(self):
        snapshot = make_snapshot()
        data = snapshot.to_data()
        assert Snapshot.from_data(data).id == Snapshot.from_data(data).id == snapshot.id

    def test_entry_order_does_not_matter(self):
        snapshot = make_snapshot({"a": HASH, "b": "1" * 64, "c": "2" * 64})
        reordered = {
            p: e.to_data() for p, e in reversed(list(snapshot.entries.items()))
        }

        data = snapshot.to_data()
        data["entries"] = reordered

        assert Snapshot.from_data(data) == snapshot

    def test_loaded_entries_are_read_only(self):
        loaded = Snapshot.from_data(make_snapshot().to_data())
        with pytest.raises(TypeError):
            loaded.entries["x"] = ENTRY  # pyright: ignore[reportIndexIssue]

    def test_loaded_entries_are_a_copy(self):
        data = make_snapshot({"a.txt": HASH}).to_data()
        entries = dict(data["entries"])
        data["entries"] = entries  # keep our own reference to the dict passed in
        loaded = Snapshot.from_data(data)

        entries["x"] = ENTRY.to_data()  # changing the data afterwards...

        assert "x" not in loaded.entries  # ...doesn't change the snapshot

    @pytest.mark.parametrize(
        ("entries", "changed"),
        [
            pytest.param({"a": HASH}, {"b": HASH}, id="different path"),
            pytest.param({"a": HASH}, {"a": "1" * 64}, id="different hash"),
            pytest.param({"a": HASH, "b": HASH}, {"a": HASH}, id="entry removed"),
            pytest.param({"a": HASH}, {"a": HASH, "b": HASH}, id="entry added"),
            pytest.param(
                {"a": HASH, "b": "1" * 64},
                {"a": "1" * 64, "b": HASH},
                id="hashes swapped",
            ),
            # without length prefixes, "ab"+"c" and "a"+"bc" would hash the same bytes
            pytest.param({"ab": "c"}, {"a": "bc"}, id="ambiguous concatenation"),
        ],
    )
    def test_changed_entries_rejected(
        self, entries: dict[str, str], changed: dict[str, str]
    ):
        snapshot = make_snapshot(entries)
        with pytest.raises(InvalidSnapshotError):
            data = snapshot.to_data()
            data["entries"] = {p: entry(h).to_data() for p, h in changed.items()}
            _ = Snapshot.from_data(data)

    @pytest.mark.parametrize("field", ["size", "mtime_ns", "mode"])
    def test_changed_metadata_rejected(self, field: str):
        snapshot = make_snapshot({"a": HASH})
        with pytest.raises(InvalidSnapshotError):
            data = snapshot.to_data()
            changed = dataclasses.replace(ENTRY, **{field: 1})
            data["entries"] = {"a": changed.to_data()}
            _ = Snapshot.from_data(data)

    @pytest.mark.parametrize(
        ("message", "changed"),
        [
            pytest.param("one", "two", id="different message"),
            pytest.param(None, "added", id="message added"),
            pytest.param("removed", None, id="message removed"),
            pytest.param("", None, id="empty vs no message"),
        ],
    )
    def test_changed_message_rejected(self, message: str | None, changed: str | None):
        snapshot = make_snapshot(message=message)
        with pytest.raises(InvalidSnapshotError):
            data = snapshot.to_data()
            data["message"] = changed
            _ = Snapshot.from_data(data)

    def test_changed_time_rejected(self):
        snapshot = make_snapshot()
        later = snapshot.created_at + timedelta(seconds=1)

        with pytest.raises(InvalidSnapshotError):
            data = snapshot.to_data()
            data["created_at"] = later.isoformat()
            _ = Snapshot.from_data(data)

    def test_changed_id_rejected(self):
        snapshot = make_snapshot()
        with pytest.raises(InvalidSnapshotError):
            data = snapshot.to_data()
            data["id"] = "f" * 64
            _ = Snapshot.from_data(data)


class TestInvalidSnapshotError:
    def test_names_both_ids(self):
        snapshot = make_snapshot(message="original")
        data = snapshot.to_data()
        data["message"] = "edited"

        with pytest.raises(InvalidSnapshotError) as caught:
            _ = Snapshot.from_data(data)

        error = caught.value
        assert error.id == snapshot.id
        assert error.actual_id != snapshot.id
        assert snapshot.id[:8] in str(error)
        assert error.actual_id[:8] in str(error)

    def test_actual_id_is_the_id_of_the_contents(self):
        snapshot = make_snapshot(message="original")
        data = snapshot.to_data()
        data["message"] = "edited"

        with pytest.raises(InvalidSnapshotError) as caught:
            _ = Snapshot.from_data(data)

        data["id"] = caught.value.actual_id  # re-id the edited snapshot...
        assert Snapshot.from_data(data).message == "edited"  # ...and it loads


class TestDisplay:
    def test_str_shows_short_id_count_and_message(self):
        snapshot = make_snapshot({"a": HASH, "b": HASH}, message="nightly")
        text = str(snapshot)

        assert text.startswith(snapshot.id[:8])
        assert "2 files" in text
        assert text.endswith("nightly")

    def test_str_singular_file(self):
        assert "1 file " in str(make_snapshot({"a": HASH}))

    def test_str_without_message(self):
        assert str(make_snapshot()).endswith("(no message)")

    def test_repr_hides_entries(self):
        text = repr(make_snapshot({"secret/path.txt": HASH}))
        assert "secret/path.txt" not in text
        assert "<1 files>" in text
