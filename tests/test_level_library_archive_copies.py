import hashlib
import json
import os
import stat
import zipfile
import zlib
from pathlib import Path

import pytest

from adofai_publisher import level_library as library


def _chart(song="The Last Page", angles=None):
    return json.dumps({"settings": {"song": song}, "angleData": angles or [0, 90]}).encode()


def _package_pair(tmp_path, members=None, wrapper="", suffix=".zip"):
    root = tmp_path / "levels"
    folder = root / "The Last Page"
    folder.mkdir(parents=True)
    archive = root / f"The Last Page{suffix}"
    members = members if members is not None else {"level.adofai": _chart(), "song.ogg": b"audio"}
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, payload in members.items():
            package.writestr(wrapper + name, payload)
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
    return root, folder, archive


def _files(root):
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()
    }


@pytest.mark.parametrize("suffix", [".zip", ".adozip"])
@pytest.mark.parametrize("wrapper", ["", "Outer/", "Outer/Inner/"])
def test_scan_skips_only_proven_copies_without_changing_files(tmp_path, suffix, wrapper):
    root, folder, archive = _package_pair(tmp_path, wrapper=wrapper, suffix=suffix)
    before = _files(root)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    first = database.scan(root)
    assert first.created_count == 1
    assert first.failed_count == first.skipped_count == 0
    assert {entry["path"] for entry in database.all()} == {str(folder / "level.adofai")}
    second = database.scan(root)
    assert second.created_count == 0
    assert second.updated_count == 1
    assert _files(root) == before
    assert archive.is_file()


def test_common_prefix_can_be_partially_removed(tmp_path):
    root, folder, archive = _package_pair(
        tmp_path, members={"Inner/level.adofai": _chart()}, wrapper="Outer/"
    )
    assert library._archive_has_extracted_copy(archive, {folder / "Inner"})


@pytest.mark.parametrize("changed", ["level.adofai", "alternate.adofai", "song.ogg", "cover.png"])
def test_same_named_package_with_any_different_content_is_imported(tmp_path, changed):
    members = {
        "level.adofai": _chart(),
        "alternate.adofai": _chart(angles=[0, 180]),
        "song.ogg": b"audio",
        "cover.png": b"image",
    }
    root, folder, archive = _package_pair(tmp_path, members=members)
    (folder / changed).write_bytes(
        _chart(song="Another Song") if changed.endswith(".adofai") else b"other"
    )
    before = _files(root)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    first = database.scan(root)
    assert first.created_count == 2
    assert len(database.all()) == 2
    assert {entry["path"] for entry in database.all()} == {str(folder / "level.adofai"), str(archive)}
    second = database.scan(root)
    assert second.created_count == 0
    assert second.updated_count == 2
    assert _files(root) == before


def test_direct_parent_matches_and_ignores_independent_archives(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    archive.rename(folder / archive.name)
    archive = folder / archive.name
    with zipfile.ZipFile(folder / "Independent.adozip", "w") as package:
        package.writestr("level.adofai", _chart("Independent"))
    database = library.LevelLibraryDB(tmp_path / "library.json")
    database.scan(root)
    assert {entry["song"] for entry in database.all()} == {"The Last Page", "Independent"}
    assert all(entry["path"] != str(archive) for entry in database.all())


def test_parent_with_unrelated_loose_chart_does_not_hide_zip(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    archive.rename(root / "Different.zip")
    archive = root / "Different.zip"
    (root / "unrelated.adofai").write_bytes(_chart("Unrelated"))
    (folder / "song.ogg").write_bytes(b"other")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    database.scan(root)
    assert len(database.all()) == 3
    assert any(entry["path"] == str(archive) for entry in database.all())


def test_nested_archive_is_not_ignored_inside_zip(tmp_path):
    root, folder, archive = _package_pair(
        tmp_path, members={"level.adofai": _chart(), "extra.zip": b"nested content"}
    )
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_metadata_and_directory_entries_are_ignored_consistently(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    with zipfile.ZipFile(archive, "a") as package:
        package.writestr("__MACOSX/", b"")
        package.writestr("__MACOSX/._level.adofai", b"different metadata")
        package.writestr("empty/", b"")
    (folder / "__MACOSX").mkdir()
    (folder / "__MACOSX" / "._level.adofai").write_bytes(b"local metadata")
    assert library._archive_has_extracted_copy(archive, {folder})


@pytest.mark.parametrize("member", [
    "../level.adofai", "/level.adofai", "C:/level.adofai", "safe/../level.adofai",
    "safe//level.adofai", "CON.adofai", "CON .adofai", "bad./level.adofai", "level.adofai:stream",
    "unsafe/../", "__MACOSX/../unsafe",
])
def test_unsafe_members_never_prove_a_copy(tmp_path, member):
    root, folder, archive = _package_pair(tmp_path)
    with zipfile.ZipFile(archive, "a") as package:
        package.writestr(member, _chart())
    assert not library._archive_has_extracted_copy(archive, {folder})


@pytest.mark.parametrize("member", ["level.adofai", "LEVEL.ADOFAI"])
def test_duplicate_or_case_colliding_members_never_prove_a_copy(tmp_path, member):
    root, folder, archive = _package_pair(tmp_path)
    with zipfile.ZipFile(archive, "a") as package:
        if member == "level.adofai":
            with pytest.warns(UserWarning, match="Duplicate name"):
                package.writestr(member, _chart())
        else:
            package.writestr(member, _chart())
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_zip_symlink_never_proves_a_copy(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    member = zipfile.ZipInfo("link")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "a") as package:
        package.writestr(member, "level.adofai")
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_reparse_directory_never_proves_a_copy(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)
    original = Path.lstat

    class ReparseStat:
        st_mode = stat.S_IFDIR | 0o755
        st_file_attributes = 0x400

    def fake_lstat(path, *args, **kwargs):
        return ReparseStat() if path == folder else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    assert not library._archive_has_extracted_copy(archive, {folder})


@pytest.mark.parametrize("failure", [OSError("unreadable"), zipfile.BadZipFile("CRC")])
def test_read_or_crc_error_does_not_hide_archive(tmp_path, monkeypatch, failure):
    root, folder, archive = _package_pair(tmp_path)
    original = library._copy_stream_digest

    def fail_resource(stream, expected_size, budget):
        if expected_size == len(b"audio"):
            raise failure
        return original(stream, expected_size, budget)

    monkeypatch.setattr(library, "_copy_stream_digest", fail_resource)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)
    assert result.created_count == 2
    assert any(entry["path"] == str(archive) for entry in database.all())


def test_broken_zip_beside_same_named_directory_is_imported_with_error(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    archive.write_bytes(b"broken zip")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)
    assert result.created_count == 2
    assert result.failed_count == 1
    assert next(entry for entry in database.all() if entry["path"] == str(archive))["parse_error"]


def test_real_resource_crc_failure_does_not_hide_archive(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as package:
        package.writestr("level.adofai", (folder / "level.adofai").read_bytes())
        package.writestr("song.ogg", b"audio")
    with zipfile.ZipFile(archive) as package:
        member = package.getinfo("song.ogg")
        offset = member.header_offset + 30 + len(member.filename.encode()) + len(member.extra)
    payload = bytearray(archive.read_bytes())
    payload[offset] ^= 1
    archive.write_bytes(payload)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)
    assert result.created_count == 2
    assert any(entry["path"] == str(archive) for entry in database.all())


def test_decompression_failure_does_not_escape_comparison(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)

    def fail_read(*args, **kwargs):
        raise zlib.error("damaged compressed data")

    monkeypatch.setattr(library, "_copy_stream_digest", fail_read)
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_different_file_sets_are_rejected_before_content_reads(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)
    (folder / "additional-resource").write_bytes(b"new")

    def unexpected_read(*args, **kwargs):
        pytest.fail("different manifests must not read file content")

    monkeypatch.setattr(library, "_copy_stream_digest", unexpected_read)
    assert not library._archive_has_extracted_copy(archive, {folder})


@pytest.mark.parametrize("limit", ["_COPY_MAX_FILES", "_COPY_MAX_BYTES", "_COPY_SCAN_BYTES"])
def test_limit_reached_keeps_both_entries(tmp_path, monkeypatch, limit):
    root, folder, archive = _package_pair(tmp_path)
    monkeypatch.setattr(library, limit, 1)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)
    assert result.created_count == 2
    assert any(entry["path"] == str(archive) for entry in database.all())


def test_scan_budget_is_shared_and_reads_are_streamed(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)
    second = root / "Second"
    second.mkdir()
    payload = _chart("Second")
    (second / "level.adofai").write_bytes(payload)
    with zipfile.ZipFile(root / "Second.zip", "w") as package:
        package.writestr("level.adofai", payload)
    pair_bytes = sum(path.stat().st_size for path in folder.iterdir()) * 2
    monkeypatch.setattr(library, "_COPY_SCAN_BYTES", pair_bytes + 1)
    monkeypatch.setattr(library, "_COPY_CHUNK_SIZE", 7)
    original = library._copy_stream_digest
    budgets = []

    def record_budget(stream, expected_size, budget):
        budgets.append(budget)
        return original(stream, expected_size, budget)

    monkeypatch.setattr(library, "_copy_stream_digest", record_budget)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    database.scan(root)
    assert len(database.all()) == 3
    assert budgets
    assert len({id(budget) for budget in budgets}) == 1
    assert budgets[0].remaining >= 0


def test_changes_during_comparison_cannot_prove_a_copy(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)
    original = library._copy_stream_digest
    changed = False

    def mutate_after_read(stream, expected_size, budget):
        nonlocal changed
        result = original(stream, expected_size, budget)
        if not changed:
            changed = True
            (folder / "new-resource").write_bytes(b"new")
        return result

    monkeypatch.setattr(library, "_copy_stream_digest", mutate_after_read)
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_source_archive_change_during_comparison_cannot_prove_a_copy(tmp_path, monkeypatch):
    root, folder, archive = _package_pair(tmp_path)
    original = library._copy_stream_digest
    changed = False

    def mutate_archive_after_read(stream, expected_size, budget):
        nonlocal changed
        result = original(stream, expected_size, budget)
        if not changed:
            changed = True
            info = archive.stat()
            os.utime(archive, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000000))
        return result

    monkeypatch.setattr(library, "_copy_stream_digest", mutate_archive_after_read)
    assert not library._archive_has_extracted_copy(archive, {folder})


def test_existing_archive_index_is_not_removed_when_copy_appears(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    (folder / "song.ogg").write_bytes(b"different")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    database.scan(root)
    stored = next(entry for entry in database.all() if entry["path"] == str(archive))
    stored["collection"] = "Keep me"
    (folder / "song.ogg").write_bytes(b"audio")
    database.scan(root)
    assert len(database.all()) == 2
    assert database.get(stored["key"])["collection"] == "Keep me"


def test_comparison_failure_does_not_skip_later_good_archives(tmp_path):
    root, folder, archive = _package_pair(tmp_path)
    (root / "Broken.zip").write_bytes(b"broken")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)
    assert result.failed_count == 1
    assert len(database.all()) == 2
    assert all(entry["path"] != str(archive) for entry in database.all())
