import json
import os
import stat
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from adofai_publisher import level_library as library
from adofai_publisher import workers


def _chart(folder, name="level.adofai", song="Synthetic", angles=(0, 90, 180)):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(
        json.dumps(
            {
                "angleData": list(angles),
                "settings": {
                    "song": song,
                    "artist": "Synthetic Artist",
                    "author": "Synthetic Charter",
                    "bpm": 180,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _archive(path, *, chart=True, payload=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as package:
        if chart:
            package.writestr(
                "level.adofai",
                payload
                or json.dumps(
                    {"angleData": [0, 90, 180], "settings": {"song": path.stem}},
                    ensure_ascii=False,
                ),
            )
        else:
            package.writestr("readme.txt", "synthetic package without chart")
    return path


def _run_worker(worker):
    outcomes = []
    for name in ("finished", "failed", "cancelled"):
        getattr(worker, name).connect(
            lambda value, kind=name: outcomes.append((kind, value))
        )
    worker.run()
    assert len(outcomes) == 1
    return outcomes[0]


def _find_issue(issues, path):
    wanted = os.path.abspath(str(path))
    matches = [issue for issue in issues if issue.get("path") == wanted]
    assert len(matches) == 1, (wanted, issues)
    return matches[0]


def _assert_issue_shape(issue):
    assert set(issue) == {"path", "kind", "reason", "retryable"}
    assert isinstance(issue["path"], str)
    assert os.path.isabs(issue["path"])
    assert isinstance(issue["kind"], str) and "一" <= issue["kind"] <= "龥"
    assert isinstance(issue["reason"], str) and issue["reason"]
    assert any("\u4e00" <= char <= "\u9fff" for char in issue["kind"])
    assert any("\u4e00" <= char <= "\u9fff" for char in issue["reason"])
    assert type(issue["retryable"]) is bool


def test_worker_payload_reports_parse_and_no_chart_issues(tmp_path):
    root = tmp_path / "levels"
    good = _chart(root / "P" / "P10" / "Good", song="Good")
    broken = root / "Broken" / "level.adofai"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not-json", encoding="utf-8")
    no_chart = _archive(root / "NoChart.zip", chart=False)

    worker = workers.LevelScanWorker(
        str(tmp_path / "library.json"), str(root), extract_archives=False
    )
    outcome, payload = _run_worker(worker)

    assert outcome == "finished"
    assert payload["extract_archives"] is False
    assert isinstance(payload["issues"], list)
    assert all(isinstance(issue, dict) for issue in payload["issues"])
    for field in (
        "count",
        "created",
        "updated",
        "failed",
        "skipped",
        "scan_errors",
        "extracted",
        "extract_errors",
        "directory",
    ):
        assert field in payload
    assert (payload["count"], payload["created"], payload["failed"], payload["skipped"]) == (
        2,
        2,
        1,
        1,
    )
    entries = library.LevelLibraryDB(worker.library_path).all()
    entries_by_path = {entry["path"]: entry for entry in entries}
    assert set(entries_by_path) == {str(good), str(broken)}
    assert (entries_by_path[str(good)]["category"], entries_by_path[str(good)]["band"]) == (
        "P",
        "P10",
    )
    broken_entry = entries_by_path[str(broken)]
    assert broken_entry["parse_error"]

    for issue in payload["issues"]:
        _assert_issue_shape(issue)
    broken_issue = _find_issue(payload["issues"], broken)
    assert broken_issue["retryable"] is True
    assert "解析" in broken_issue["kind"]
    assert broken_issue["reason"] == broken_entry["parse_error"]
    no_chart_issue = _find_issue(payload["issues"], no_chart)
    assert no_chart_issue["retryable"] is False
    assert "无谱面" in no_chart_issue["kind"]
    assert ".adofai" in no_chart_issue["reason"]


def test_root_and_unreadable_directory_issues_are_not_retryable(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    good = _chart(root / "Good")
    blocked = root / "Blocked"
    blocked.mkdir()
    _chart(blocked / "Hidden")
    real_scandir = os.scandir

    def fail_blocked(path):
        if Path(path) == blocked:
            raise PermissionError("synthetic inaccessible directory")
        return real_scandir(path)

    monkeypatch.setattr(library.os, "scandir", fail_blocked)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)

    assert [entry["path"] for entry in result.values()] == [str(good)]
    for issue in result.issues:
        _assert_issue_shape(issue)
    directory_issue = _find_issue(result.issues, blocked)
    assert directory_issue["retryable"] is False
    assert "目录" in directory_issue["reason"]
    assert "synthetic inaccessible directory" in directory_issue["reason"]

    missing = tmp_path / "missing-root"
    failed_root = database.scan(missing)
    assert not failed_root
    assert failed_root.failed_count == 1
    root_issue = _find_issue(failed_root.issues, missing)
    _assert_issue_shape(root_issue)
    assert root_issue["retryable"] is False
    assert "根目录" in root_issue["reason"]


def test_entry_stat_failure_and_junction_skip_issues(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    root.mkdir()
    locked = root / "locked.adofai"
    linked = root / "linked-folder"
    real_scandir = os.scandir

    class FakeEntry:
        def __init__(self, path, mode):
            self.path = str(path)
            self.name = path.name
            self._mode = mode

        def stat(self, *, follow_symlinks=True):
            if self._mode is None:
                raise PermissionError("synthetic entry stat denied")
            return SimpleNamespace(st_mode=self._mode, st_file_attributes=0x400)

    class FakeScan:
        def __enter__(self):
            return iter(
                (
                    FakeEntry(locked, None),
                    FakeEntry(linked, stat.S_IFDIR | 0o755),
                )
            )

        def __exit__(self, *args):
            return False

    def fake_scandir(path):
        if Path(path) == root:
            return FakeScan()
        return real_scandir(path)

    monkeypatch.setattr(library.os, "scandir", fake_scandir)
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(root)

    assert (result.failed_count, result.skipped_count, len(result)) == (1, 1, 0)
    for issue in result.issues:
        _assert_issue_shape(issue)
    locked_issue = _find_issue(result.issues, locked)
    assert locked_issue["retryable"] is True
    assert "synthetic entry stat denied" in locked_issue["reason"]
    link_issue = _find_issue(result.issues, linked)
    assert link_issue["retryable"] is False
    assert "联接" in link_issue["kind"]
    assert "重解析" in link_issue["reason"]


def test_archive_extraction_failure_and_no_chart_skip_issues(tmp_path):
    root = tmp_path / "levels"
    good = _archive(root / "Good.zip")
    bad = root / "Bad.zip"
    bad.write_bytes(b"PK\x03\x04truncated")
    no_chart = _archive(root / "NoChart.zip", chart=False)

    worker = workers.LevelScanWorker(
        str(tmp_path / "library.json"), str(root), extract_archives=True
    )
    outcome, payload = _run_worker(worker)

    assert outcome == "finished"
    assert payload["extract_archives"] is True
    assert payload["extracted"] == 1
    assert len(payload["extract_errors"]) == 2
    for issue in payload["issues"]:
        _assert_issue_shape(issue)
    bad_issue = _find_issue(payload["issues"], bad)
    assert bad_issue["retryable"] is True
    assert "解压" in bad_issue["kind"]
    no_chart_issue = _find_issue(payload["issues"], no_chart)
    assert no_chart_issue["retryable"] is False
    assert "无谱面" in no_chart_issue["kind"]
    assert "没有找到 .adofai" in no_chart_issue["reason"]
    entries = library.LevelLibraryDB(worker.library_path).all()
    assert len(entries) == 1
    assert Path(entries[0]["path"]).suffix == ".adofai"
    assert good.with_suffix("").is_dir()


def test_worker_reports_archive_migration_failure_as_retryable(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    archive = _archive(root / "Song.zip")

    def fail_migration(self, key, extraction):
        raise OSError("synthetic migrate failure")

    monkeypatch.setattr(library.LevelLibraryDB, "apply_archive_extraction", fail_migration)
    worker = workers.LevelScanWorker(
        str(tmp_path / "library.json"), str(root), extract_archives=True
    )
    outcome, payload = _run_worker(worker)

    assert outcome == "finished"
    assert payload["extracted"] == 0
    assert len(payload["extract_errors"]) == 1
    assert len(payload["issues"]) == 1
    issue = payload["issues"][0]
    _assert_issue_shape(issue)
    assert issue["path"] == str(archive)
    assert issue["retryable"] is True
    assert "迁移" in issue["kind"]
    assert "synthetic migrate failure" in issue["reason"]
    assert not archive.with_suffix("").exists()


@pytest.mark.parametrize("mode", ["db", "worker"])
def test_retry_paths_scan_only_selected_source_without_traversal(tmp_path, monkeypatch, mode):
    root = tmp_path / "levels"
    selected = _chart(root / "P" / "P10" / "Selected", song="Selected")
    sibling = _chart(root / "P" / "P10" / "Sibling", song="Sibling")
    sibling.write_text("{broken sibling must not be read", encoding="utf-8")
    real_scandir = os.scandir

    def forbidden_scandir(path):
        pytest.fail(f"retry mode traversed a directory: {path}")

    monkeypatch.setattr(library.os, "scandir", forbidden_scandir)
    library_path = tmp_path / "library.json"
    if mode == "db":
        database = library.LevelLibraryDB(library_path)
        result = database.scan(root, retry_paths=[str(selected)])
        assert result.issues == []
        assert result.created_count == 1
        entries = database.all()
    else:
        worker = workers.LevelScanWorker(
            str(library_path), str(root), retry_paths=[str(selected)]
        )
        outcome, payload = _run_worker(worker)
        assert outcome == "finished"
        assert payload["issues"] == []
        assert (payload["count"], payload["created"]) == (1, 1)
        entries = library.LevelLibraryDB(library_path).all()

    monkeypatch.setattr(library.os, "scandir", real_scandir)
    assert [(entry["path"], entry["category"], entry["band"]) for entry in entries] == [
        (str(selected), "P", "P10")
    ]


def test_retry_archive_extracts_and_migrates_only_selected_file(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    selected = _archive(root / "Selected.zip")
    other = _archive(root / "Other.zip")
    real_scandir = os.scandir
    traversed = []

    def record_scandir(path):
        traversed.append(Path(path))
        return real_scandir(path)

    monkeypatch.setattr(library.os, "scandir", record_scandir)
    worker = workers.LevelScanWorker(
        str(tmp_path / "library.json"),
        str(root),
        extract_archives=True,
        retry_paths=[str(selected)],
    )
    outcome, payload = _run_worker(worker)

    assert outcome == "finished"
    assert payload["extract_archives"] is True
    assert (payload["count"], payload["extracted"], payload["issues"]) == (1, 1, [])
    entries = library.LevelLibraryDB(worker.library_path).all()
    assert len(entries) == 1
    assert Path(entries[0]["path"]) == root / "Selected" / "level.adofai"
    assert entries[0]["variant"] == "level.adofai"
    assert selected.with_suffix("").is_dir()
    assert not other.with_suffix("").exists()
    assert root not in traversed
    assert all(not path.is_relative_to(other.with_suffix("")) for path in traversed)


def test_retry_paths_reject_unsafe_or_nonfile_targets_without_scanning(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    directory = root / "Directory"
    _chart(directory)
    outside = _chart(tmp_path / "Outside")
    missing = root / "Missing.adofai"
    linked = root / "Linked.adofai"
    unknown = root / "Unknown.txt"
    unknown.write_text("synthetic unknown", encoding="utf-8")
    real_lstat = Path.lstat

    class ReparseStat:
        st_mode = stat.S_IFLNK | 0o777
        st_file_attributes = 0x400

    def fake_lstat(path, *args, **kwargs):
        if Path(path) == linked:
            return ReparseStat()
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.setattr(library.os, "scandir", lambda path: pytest.fail("traversed parent"))
    monkeypatch.setattr(library, "parse_ard", lambda *args, **kwargs: pytest.fail("parsed source"))
    database = library.LevelLibraryDB(tmp_path / "library.json")
    result = database.scan(
        root,
        retry_paths=[
            str(directory),
            str(outside),
            str(missing),
            str(linked),
            str(unknown),
        ],
    )

    assert not result
    assert (result.failed_count, result.skipped_count) == (4, 1)
    assert len(result.issues) == 5
    for issue in result.issues:
        _assert_issue_shape(issue)
        assert issue["retryable"] is False
    directory_issue = _find_issue(result.issues, directory)
    outside_issue = _find_issue(result.issues, outside)
    missing_issue = _find_issue(result.issues, missing)
    linked_issue = _find_issue(result.issues, linked)
    unknown_issue = _find_issue(result.issues, unknown)
    assert "目录" in directory_issue["reason"]
    assert "根目录" in outside_issue["reason"]
    assert "不存在" in missing_issue["reason"]
    assert "重解析点" in linked_issue["reason"]
    assert "受支持" in unknown_issue["reason"]


def test_full_scan_preserves_extracted_dedupe_and_saved_variant(tmp_path):
    root = tmp_path / "levels"
    folder = root / "P" / "P10" / "Song"
    main = _chart(folder, name="main.adofai", song="Main", angles=(0, 90, 180, 270))
    variant = _chart(folder, name="level nerf.adofai", song="Nerf", angles=(0, 90))
    archive = root / "P" / "P10" / "Song.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("main.adofai", main.read_bytes())
        package.writestr("level nerf.adofai", variant.read_bytes())

    database = library.LevelLibraryDB(tmp_path / "library.json")
    first = database.scan(root)
    assert first.issues == []
    assert len(first) == 1
    entry = next(iter(first.values()))
    assert entry["path"] == str(main)
    assert entry["variant"] == "main.adofai"

    database.set_variant(entry["key"], "level nerf.adofai")
    second = database.scan(root)
    assert second.issues == []
    assert len(second) == 1
    kept = database.get(entry["key"])
    assert kept["variant"] == "level nerf.adofai"
    assert kept["song"] == "Nerf"

    blocked_retry = database.scan(root, retry_paths=[str(main)])
    assert blocked_retry.failed_count == 1
    assert len(blocked_retry.issues) == 1
    blocked_issue = blocked_retry.issues[0]
    _assert_issue_shape(blocked_issue)
    assert blocked_issue["path"] == str(main)
    assert blocked_issue["retryable"] is False
    assert "重新导入" in blocked_issue["reason"]
    selected = database.get(entry["key"])
    assert selected["path"] == str(main)
    assert selected["variant"] == "level nerf.adofai"
    assert selected["song"] == "Nerf"


def test_saved_variant_parse_failure_guides_reimport_without_switching(tmp_path):
    root = tmp_path / "levels"
    folder = root / "Unranked" / "Song"
    main = _chart(folder, name="main.adofai", song="Main")
    variant = _chart(folder, name="extra.adofai", song="Extra")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    database.scan(root)
    entry = database.all()[0]
    database.set_variant(entry["key"], "extra.adofai")
    variant.write_text("{broken selected variant", encoding="utf-8")

    failed = database.scan(root)
    failure = _find_issue(failed.issues, main)
    _assert_issue_shape(failure)
    assert failure["retryable"] is False
    assert "重新导入" in failure["reason"]
    kept = database.get(entry["key"])
    assert kept["path"] == str(main)
    assert kept["variant"] == "extra.adofai"
    assert kept["parse_error"]

    retried = database.scan(root, retry_paths=[str(main)])
    assert retried.failed_count == 1
    retry_issue = _find_issue(retried.issues, main)
    _assert_issue_shape(retry_issue)
    assert retry_issue["retryable"] is False
    assert "重新导入" in retry_issue["reason"]
    still = database.get(entry["key"])
    assert still["path"] == str(main)
    assert still["variant"] == "extra.adofai"


def test_retry_scan_cancellation_rolls_back_partial_entries(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    first = _chart(root / "First", song="First")
    second = _chart(root / "Second", song="Second")
    database = library.LevelLibraryDB(tmp_path / "library.json")
    event = threading.Event()
    original = library.parse_ard
    calls = []

    def parse_and_cancel(path):
        profile = original(path)
        calls.append(path)
        if len(calls) == 1:
            event.set()
        return profile

    monkeypatch.setattr(library, "parse_ard", parse_and_cancel)
    with pytest.raises(library.ScanCancelled):
        database.scan(
            root,
            retry_paths=[str(first), str(second)],
            cancel_event=event,
        )
    assert calls == [str(first)]
    assert database.all() == []
    assert not database.path.exists()
