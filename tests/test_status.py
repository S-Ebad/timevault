"""Tests for Changes: comparing two {path: entry} maps."""

from tests.helpers import entry
from timevault.status import Change, Changes

A, B, C = entry("a" * 64), entry("b" * 64), entry("c" * 64)


def test_identical_maps_have_no_changes():
    changes = Changes.between({"x": A, "y": B}, {"x": A, "y": B})

    assert not changes
    assert changes.by_path() == []


def test_both_empty_has_no_changes():
    assert not Changes.between({}, {})


def test_everything_added_when_old_is_empty():
    changes = Changes.between({}, {"x": A, "y": B})

    assert changes.added == {"x", "y"}
    assert not changes.changed
    assert not changes.removed


def test_everything_removed_when_new_is_empty():
    changes = Changes.between({"x": A}, {})
    assert changes.removed == {"x"}


def test_each_kind_of_change():
    old = {"same": A, "edited": A, "gone": A}
    new = {"same": A, "edited": B, "fresh": C}

    changes = Changes.between(old, new)

    assert changes.added == {"fresh"}
    assert changes.changed == {"edited"}
    assert changes.removed == {"gone"}
    assert changes


def test_new_mtime_alone_is_not_a_change():
    changes = Changes.between({"x": entry(mtime_ns=1)}, {"x": entry(mtime_ns=2)})
    assert not changes


def test_new_permissions_are_a_change():
    changes = Changes.between({"x": entry(mode=0o644)}, {"x": entry(mode=0o755)})
    assert changes.changed == {"x"}


def test_moved_file_is_removed_and_added():
    changes = Changes.between({"old/name": A}, {"new/name": A})

    assert changes.removed == {"old/name"}
    assert changes.added == {"new/name"}
    assert not changes.changed


def test_of_returns_the_paths_for_each_kind():
    changes = Changes.between({"gone": A, "edited": A}, {"edited": B, "fresh": C})

    assert changes.of(Change.ADDED) == {"fresh"}
    assert changes.of(Change.CHANGED) == {"edited"}
    assert changes.of(Change.REMOVED) == {"gone"}


def test_by_path_is_sorted_by_path_not_by_kind():
    changes = Changes.between({"b": A, "c": A}, {"a": A, "b": B})

    assert changes.by_path() == [
        ("a", Change.ADDED),
        ("b", Change.CHANGED),
        ("c", Change.REMOVED),
    ]


def test_symbols_are_distinct_ascii():
    symbols = [c.symbol for c in Change]

    assert symbols == ["+", "~", "-"]
    assert all(s.isascii() for s in symbols)


class TestNewDirs:
    def test_everything_new(self):
        changes = Changes.between({}, {"top.txt": A, "a/x": A, "a/b/y": A, "c/z": A})
        assert changes.new_dirs == {"a", "c"}

    def test_folder_with_a_known_file_is_not_new(self):
        changes = Changes.between({"a/old": A}, {"a/old": A, "a/new": B})
        assert changes.new_dirs == frozenset()

    def test_only_the_outermost_new_folder(self):
        changes = Changes.between({"a/old": A}, {"a/old": A, "a/b/c/new": B})
        assert changes.new_dirs == {"a/b"}

    def test_folder_known_only_through_a_removed_file_is_not_new(self):
        # the old file is gone, but the folder held something before
        changes = Changes.between({"a/old": A}, {"a/new": B})
        assert changes.new_dirs == frozenset()

    def test_known_folder_deeper_down_counts(self):
        # "a" is known because "a/b/old" was in it
        changes = Changes.between({"a/b/old": A}, {"a/b/old": A, "a/x": B})
        assert changes.new_dirs == frozenset()

    def test_similar_names_are_different_folders(self):
        changes = Changes.between({"ab/old": A}, {"ab/old": A, "a/new": B})
        assert changes.new_dirs == {"a"}

    def test_by_path_collapses_new_folders(self):
        old = {"keep.txt": A, "gone.txt": A}
        new = {"keep.txt": B, "new/x": A, "new/deep/y": A, "top.txt": C}

        changes = Changes.between(old, new)

        assert changes.by_path(collapse_new_dirs=True) == [
            ("gone.txt", Change.REMOVED),
            ("keep.txt", Change.CHANGED),
            ("new/", Change.ADDED),
            ("top.txt", Change.ADDED),
        ]
        assert ("new/deep/y", Change.ADDED) in changes.by_path()
