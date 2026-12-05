import hashlib
import json
from pathlib import Path
import random
import zipfile

from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.level_organizer import (
    apply_organize_plan,
    build_organize_plan,
    undo_last_organize,
)
from adofai_publisher.models import LevelInfo


def _inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()
    }


def test_81_scanned_then_bound_mixed_units_organize_and_undo(tmp_path):
    generator = random.Random(81)
    root = tmp_path / "synthetic-levels"
    root.mkdir()
    expected = {}
    for index in range(81):
        song = f"Synthetic {index:02d}"
        folder = root
        if index % 9 == 0:
            folder = root
        elif index % 6 == 0:
            folder /= "shared-archives"
        else:
            folder /= f"container-{index:02d}"
            for depth in range(generator.randrange(5)):
                folder /= f"layer-{depth}"
        folder.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({
            "angleData": [0, 90, 180, 270, index],
            "settings": {"song": song, "artist": "Synthetic", "author": "Synthetic", "bpm": 180},
            "actions": [],
        }).encode("utf-8")
        if index % 3 == 0:
            path = folder / f"chart-{index:02d}.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("level.adofai", payload)
                archive.writestr("song.ogg", f"audio-{index}".encode())
        else:
            folder /= f"chart-{index:02d}"
            folder.mkdir()
            path = folder / "level.adofai"
            path.write_bytes(payload)
            (folder / "song.ogg").write_bytes(f"audio-{index}".encode())
        series = "PGU"[index % 3]
        expected[song] = (980000 + index, f"{series}{index % 20 + 1}", path)
    marker = root / "unindexed-neighbor.txt"
    marker.write_bytes(b"synthetic marker must stay here")
    original = _inventory(root)
    db = LevelLibraryDB(tmp_path / "library.json")
    scanned = db.scan(root)
    assert len(scanned) == 81
    assert scanned.failed_count == 0
    for entry in list(db.all()):
        tuf_id, difficulty, _ = expected[entry["song"]]
        bound = db.bind_tuf(
            entry["key"], LevelInfo(tuf_id=tuf_id, song=entry["song"], difficulty=difficulty)
        )
        assert bound["key"] == f"tuf:{tuf_id}"
        db.assign_collection(bound["key"], "Synthetic classification")
        db.assign_collection(bound["key"], "")
    db.save()
    db = LevelLibraryDB(db.path)
    plan = build_organize_plan(db, root)
    assert plan.counts() == {"move": 81, "same": 0, "conflict": 0, "skip": 0}
    result = apply_organize_plan(db, plan, tmp_path / "history")
    assert result.moved == 81 and result.failed == 0, result.errors
    assert marker.read_bytes() == b"synthetic marker must stay here"
    db = LevelLibraryDB(db.path)
    assert build_organize_plan(db, root).counts() == {"move": 0, "same": 81, "conflict": 0, "skip": 0}
    for entry in db.all():
        _, difficulty, source = expected[entry["song"]]
        target = root / difficulty[0] / difficulty / entry["song"] / source.name
        assert Path(entry["path"]) == target
        assert hashlib.sha256(target.read_bytes()).hexdigest() == original[source.relative_to(root).as_posix()]
        if source.suffix == ".zip":
            assert list(target.parent.iterdir()) == [target]
    undone = undo_last_organize(db, tmp_path / "history")
    assert undone.moved == 81 and undone.failed == 0, undone.errors
    assert _inventory(root) == original
    assert len(LevelLibraryDB(db.path).all()) == 81
