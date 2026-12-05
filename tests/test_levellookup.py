import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import requests

from adofai_publisher import levellookup
from adofai_publisher.levellookup import DownloadCancelled, LevelLookup
from adofai_publisher.models import LevelInfo


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Response(self.payload)


class _DownloadResponse:
    status_code = 200

    def iter_content(self, chunk_size=65536):
        yield b'{"chart": true}'


class _DownloadSession:
    def get(self, url, **kwargs):
        return _DownloadResponse()


class _ZipDownloadResponse:
    status_code = 200
    url = "https://cdn.tuforums.com/zips/demo/Song.zip"

    def iter_content(self, chunk_size=65536):
        yield b"PK\x03\x04demo"


class _ZipDownloadSession:
    def get(self, url, **kwargs):
        return _ZipDownloadResponse()


def test_search_uses_query_parameter():
    lookup = LevelLookup()
    session = _Session({"results": [{"id": 1, "song": "Knots"}]})
    lookup.session = session

    results = lookup.search("knots")

    assert results[0].song == "Knots"
    params = session.calls[0][1]["params"]
    assert params["query"] == "knots"
    assert "search" not in params


def test_empty_query_returns_empty_list():
    lookup = LevelLookup()
    session = _Session({"results": []})
    lookup.session = session
    assert lookup.search("   ") == []
    assert session.calls == []


def test_download_level_organizes_by_difficulty(tmp_path):
    lookup = LevelLookup()
    lookup.session = _DownloadSession()
    level = LevelInfo(
        tuf_id=17643,
        song="SUGARPOT",
        charter="3.14",
        difficulty="P10",
        dl_link="https://example.test/chart",
    )

    target = lookup.download_level(17643, tmp_path, level=level)

    assert target == tmp_path / "P" / "P10" / "SUGARPOT" / "SUGARPOT - 3.14 (17643).ard"
    assert target.is_file()


def test_download_level_can_disable_organization(tmp_path):
    lookup = LevelLookup()
    lookup.session = _DownloadSession()
    level = LevelInfo(
        tuf_id=17643,
        song="SUGARPOT",
        charter="3.14",
        difficulty="P10",
        dl_link="https://example.test/chart",
    )

    target = lookup.download_level(17643, tmp_path, level=level, organize=False)

    assert target.parent == tmp_path


def test_download_level_keeps_zip_suffix(tmp_path):
    lookup = LevelLookup()
    lookup.session = _ZipDownloadSession()
    level = LevelInfo(
        tuf_id=17643,
        song="SUGARPOT",
        charter="3.14",
        difficulty="P10",
        dl_link="https://example.test/chart",
    )

    target = lookup.download_level(17643, tmp_path, level=level)

    assert target == tmp_path / "P" / "P10" / "SUGARPOT" / "SUGARPOT - 3.14 (17643).zip"
    assert target.is_file()


class _StreamResponse:
    status_code = 200
    url = "https://example.test/chart.adofai"
    headers = {}

    def __init__(self, chunks):
        self.chunks = chunks

    def iter_content(self, chunk_size=65536):
        yield from self.chunks


def _download_lookup(chunks):
    lookup = LevelLookup()
    lookup.session = _ChartSession(_StreamResponse(chunks))
    return lookup


def _same_named_level(level_id):
    return LevelInfo(
        tuf_id=level_id,
        song="Same Song",
        dl_link=f"https://example.test/{level_id}",
    )


def _interleave_same_named_downloads(monkeypatch, tmp_path, cancel_second=False):
    """两任务先取到相同候选路径，再让第二任务等第一任务成功后写入。"""
    build_path = levellookup.build_level_path
    candidates_ready = threading.Barrier(2)
    first_finished = threading.Event()
    candidates = {}
    payloads = (b'{"chart": 1}', b'{"chart": 2}')
    cancelled = threading.Event()

    def stale_candidate(dest, level, *args, **kwargs):
        candidate = build_path(dest, level, *args, **kwargs)
        candidates[level.tuf_id] = candidate
        candidates_ready.wait(timeout=10)
        if level.tuf_id == 2:
            assert first_finished.wait(timeout=10), "first download did not finish"
        return candidate

    monkeypatch.setattr(levellookup, "build_level_path", stale_candidate)

    def download(level_id):
        try:
            return _download_lookup([payloads[level_id - 1]]).download_level(
                level_id,
                tmp_path,
                "{song}",
                level=_same_named_level(level_id),
                organize=False,
                cancel_event=cancelled if level_id == 2 else None,
                progress=(
                    (lambda *_: cancelled.set())
                    if level_id == 2 and cancel_second else None
                ),
            )
        finally:
            if level_id == 1:
                first_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(download, 1)
        second = pool.submit(download, 2)
        first_path = first.result(timeout=15)
        if cancel_second:
            with pytest.raises(DownloadCancelled):
                second.result(timeout=15)
            second_path = None
        else:
            second_path = second.result(timeout=15)
    assert candidates[1] == candidates[2] == tmp_path / "Same Song.adofai"
    return first_path, second_path, payloads


def test_download_same_named_levels_reserve_distinct_paths(tmp_path, monkeypatch):
    first, second, payloads = _interleave_same_named_downloads(monkeypatch, tmp_path)

    assert first != second
    assert first.read_bytes() == payloads[0]
    assert second.read_bytes() == payloads[1]
    assert set(tmp_path.iterdir()) == {first, second}


def test_cancel_same_named_download_keeps_other_success(tmp_path, monkeypatch):
    first, _second, payloads = _interleave_same_named_downloads(
        monkeypatch, tmp_path, cancel_second=True
    )

    assert first.is_file(), "cancelling another task removed the successful download"
    assert first.read_bytes() == payloads[0]
    assert list(tmp_path.iterdir()) == [first]


def test_download_keeps_preexisting_files_and_uses_next_suffix(tmp_path):
    existing = tmp_path / "Same Song.adofai"
    numbered = tmp_path / "Same Song-1.adofai"
    existing.write_bytes(b"user chart")
    numbered.write_bytes(b"another user chart")
    payload = b'{"chart": 3}'

    target = _download_lookup([b"", payload]).download_level(
        3, tmp_path, "{song}", level=_same_named_level(3), organize=False
    )

    assert target == tmp_path / "Same Song-2.adofai"
    assert target.read_bytes() == payload
    assert existing.read_bytes() == b"user chart"
    assert numbered.read_bytes() == b"another user chart"


def test_download_keeps_file_created_after_candidate_check(tmp_path, monkeypatch):
    build_path = levellookup.build_level_path
    existing = tmp_path / "Same Song.adofai"

    def occupied_candidate(*args, **kwargs):
        candidate = build_path(*args, **kwargs)
        candidate.write_bytes(b"created by another writer")
        return candidate

    monkeypatch.setattr(levellookup, "build_level_path", occupied_candidate)
    payload = b'{"chart": 3}'
    target = _download_lookup([payload]).download_level(
        3, tmp_path, "{song}", level=_same_named_level(3), organize=False
    )

    assert existing.read_bytes() == b"created by another writer"
    assert target == tmp_path / "Same Song-1.adofai"
    assert target.read_bytes() == payload


@pytest.mark.parametrize(
    "error, expected_type, message",
    [
        (requests.ConnectionError("broken stream"), levellookup.LookupError, "下载失败"),
        (OSError("broken disk"), levellookup.LookupError, "无法写入"),
        (RuntimeError("unexpected stream error"), RuntimeError, "unexpected stream"),
    ],
)
def test_download_stream_failure_cleans_only_owned_file(
    tmp_path, error, expected_type, message
):
    existing = tmp_path / "Same Song.adofai"
    existing.write_bytes(b"user chart")

    def chunks():
        yield b'{"angleData":'
        raise error

    with pytest.raises(expected_type, match=message):
        _download_lookup(chunks()).download_level(
            3, tmp_path, "{song}", level=_same_named_level(3), organize=False
        )

    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"user chart"


def test_download_write_error_closes_and_cleans_reserved_file(tmp_path, monkeypatch):
    real_open = Path.open
    handles = []

    class FailingWriter:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def write(self, data):
            self.handle.write(data[:3])
            raise OSError("disk full")

    def fail_write(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if path.parent == tmp_path and mode == "xb":
            handles.append(handle)
            return FailingWriter(handle)
        return handle

    monkeypatch.setattr(Path, "open", fail_write)
    with pytest.raises(levellookup.LookupError, match="无法写入"):
        _download_lookup([b'{"chart": true}']).download_level(
            3, tmp_path, "{song}", level=_same_named_level(3), organize=False
        )

    assert len(handles) == 1 and handles[0].closed
    assert not list(tmp_path.iterdir())


def test_failed_reservation_does_not_clean_unowned_candidate(tmp_path, monkeypatch):
    existing = tmp_path / "Same Song.adofai"
    existing.write_bytes(b"user chart")
    real_open = Path.open
    monkeypatch.setattr(levellookup, "build_level_path", lambda *a, **kw: existing)

    def denied_open(path, mode="r", *args, **kwargs):
        if path == existing and mode == "xb":
            raise PermissionError("cannot reserve this path")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied_open)
    with pytest.raises(levellookup.LookupError, match="无法写入"):
        _download_lookup([b'{"chart": true}']).download_level(
            3, tmp_path, "{song}", level=_same_named_level(3), organize=False
        )

    assert existing.read_bytes() == b"user chart"
    assert list(tmp_path.iterdir()) == [existing]


@pytest.mark.parametrize("phase", ["before_first", "prefetch", "stream", "progress"])
def test_download_cancellation_cleans_only_its_reservation(tmp_path, phase):
    cancelled = threading.Event()
    existing = tmp_path / "Same Song.adofai"
    existing.write_bytes(b"user chart")

    def chunks():
        if phase == "before_first":
            cancelled.set()
            yield b""
        if phase == "prefetch":
            cancelled.set()
        yield b'{"angleData":'
        if phase == "stream":
            cancelled.set()
        yield b"[0]}"

    def progress(*_args):
        if phase == "progress":
            cancelled.set()

    with pytest.raises(DownloadCancelled):
        _download_lookup(chunks()).download_level(
            3,
            tmp_path,
            "{song}",
            level=_same_named_level(3),
            organize=False,
            cancel_event=cancelled,
            progress=progress,
        )

    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"user chart"


@pytest.mark.parametrize("chunks", [[], [b"<html>not a chart</html>"]])
def test_download_invalid_response_cleans_reservation(tmp_path, chunks):
    with pytest.raises(levellookup.LookupError):
        _download_lookup(chunks).download_level(
            3, tmp_path, "{song}", level=_same_named_level(3), organize=False
        )

    assert not list(tmp_path.iterdir())


def test_download_preserves_prefetched_bom_and_final_progress(tmp_path):
    payload = b'\xef\xbb\xbf{"angleData":[0]}'
    progress = []
    target = _download_lookup([b"", payload[:6], b"", payload[6:]]).download_level(
        3,
        tmp_path,
        "{song}",
        level=_same_named_level(3),
        organize=False,
        progress=lambda received, total: progress.append((received, total)),
    )

    assert target.read_bytes() == payload
    assert progress[-1] == (len(payload), len(payload))


class _QuerySession:
    """按 query 返回不同结果的替身，用来验证候选词回退顺序。"""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def get(self, url, **kwargs):
        query = kwargs["params"]["query"]
        self.calls.append((url, kwargs))
        return _Response({"results": self.mapping.get(query, [])})


def _hit(level_id: int, song: str) -> dict:
    return {"id": level_id, "song": song}


def test_search_uses_server_limit_of_100():
    lookup = LevelLookup()
    session = _Session({"results": []})
    lookup.session = session

    lookup.search("beneath")

    assert session.calls[0][1]["params"]["limit"] == 100


def test_search_candidates_order_is_text_then_no_paren_then_no_punct():
    from adofai_publisher.levellookup import search_candidates

    assert search_candidates("Song (feat. X)") == [
        "Song (feat. X)",
        "Song",
        "Song feat X",
    ]
    assert search_candidates("  ") == []
    assert search_candidates("Beneath") == ["Beneath"]


def test_search_with_fallback_retries_without_parentheses():
    lookup = LevelLookup()
    session = _QuerySession(
        {
            "Song (feat. X)": [],
            "Song": [_hit(1, "Song"), _hit(2, "Song 2"), _hit(3, "Song 3")],
        }
    )
    lookup.session = session

    results = lookup.search_with_fallback("Song (feat. X)")

    assert [item.tuf_id for item in results] == [1, 2, 3]
    assert [call[1]["params"]["query"] for call in session.calls] == [
        "Song (feat. X)",
        "Song",
    ]
    assert session.calls[0][1]["params"]["limit"] == 100


def test_search_with_fallback_keeps_single_unique_hit():
    lookup = LevelLookup()
    session = _QuerySession({"Only One": [_hit(9, "Only One")]})
    lookup.session = session

    results = lookup.search_with_fallback("Only One")

    assert [item.tuf_id for item in results] == [9]
    assert len(session.calls) == 1


def test_is_advanced_query_recognizes_field_syntax():
    from adofai_publisher.levellookup import is_advanced_query

    for query in (
        "song:carnation",
        "artist = camellia",
        "bpm:>150, tilecount:>=1000",
        "song=goTe | song:xnor",
        "song:hello \\!artist:camellia",
        "#1234",
        "id=1234",
        "time:2m",
        "dllink:https://example.com/a.ard",
    ):
        assert is_advanced_query(query), query


def test_is_advanced_query_ignores_plain_titles():
    from adofai_publisher.levellookup import is_advanced_query

    for query in ("Re:End", "Song, Part 2", "Beneath the Vortex", "MySong:Home", "17776"):
        assert not is_advanced_query(query), query


def test_advanced_query_is_sent_once_without_fallback():
    lookup = LevelLookup()
    session = _QuerySession({"song:carnation": [_hit(1, "Carnation")]})
    lookup.session = session

    results = lookup.search_with_fallback("song:carnation")

    assert [item.tuf_id for item in results] == [1]
    assert [call[1]["params"]["query"] for call in session.calls] == ["song:carnation"]


def test_advanced_query_with_no_results_does_not_retry():
    lookup = LevelLookup()
    session = _QuerySession({})
    lookup.session = session

    assert lookup.search_with_fallback("bpm:>150, tilecount:>=1000") == []
    assert len(session.calls) == 1


def test_hash_and_id_queries_use_list_endpoint_not_get():
    for query in ("#1234", "id=1234"):
        lookup = LevelLookup()
        session = _QuerySession({query: [_hit(1234, "Carnation")]})
        lookup.session = session

        results = lookup.search_with_fallback(query)

        assert [item.tuf_id for item in results] == [1234]
        assert session.calls[0][0].endswith("/v2/database/levels")
        assert session.calls[0][1]["params"]["query"] == query


def test_level_lookup_worker_requests_fallback_with_limit_100(monkeypatch):
    from adofai_publisher import workers

    calls = []

    class FakeLookup:
        def search_with_fallback(self, query, limit=8):
            calls.append((query, limit))
            return ["level"]

    monkeypatch.setattr(workers, "LevelLookup", FakeLookup)
    worker = workers.LevelLookupWorker("beneath")
    results: list = []
    worker.finished.connect(results.append)

    worker.run()

    assert results == [["level"]]
    assert calls == [("beneath", 100)]


class _ChartResponse:
    def __init__(self, content=b"", status_code=200, headers=None):
        self.content = content
        self.status_code = status_code
        self.headers = headers or {}


class _ChartSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def _chart_bytes():
    import json

    return json.dumps(
        {
            "settings": {"bpm": 180, "song": "Online"},
            "angleData": [0, 90, 180],
            "actions": [{"floor": 1, "eventType": "SetSpeed", "speed": 2}],
        }
    ).encode("utf-8")


def test_fetch_chart_json_reads_bare_and_wrapped_payloads():
    import json

    chart = json.loads(_chart_bytes())
    for payload in (chart, {"level": chart}, {"data": chart}):
        lookup = LevelLookup()
        lookup.session = _ChartSession(
            _ChartResponse(json.dumps(payload).encode("utf-8"))
        )

        data, error = lookup.fetch_chart_json(17776)

        assert error == ""
        assert data is not None
        assert data["settings"]["song"] == "Online"
        assert data["angleData"] == [0, 90, 180]
        assert lookup.session.calls[0][0].endswith(
            "/v2/database/levels/17776/level.adofai"
        )


def test_fetch_chart_json_reports_404():
    lookup = LevelLookup()
    lookup.session = _ChartSession(_ChartResponse(b"", status_code=404))

    data, error = lookup.fetch_chart_json(424242)

    assert data is None
    assert "没有找到" in error and "424242" in error


def test_fetch_chart_json_rejects_html():
    lookup = LevelLookup()
    lookup.session = _ChartSession(
        _ChartResponse(b"<!DOCTYPE html><html><body>login</body></html>")
    )

    data, error = lookup.fetch_chart_json(17776)

    assert data is None
    assert "HTML" in error


def test_fetch_chart_json_rejects_oversized_payload():
    from adofai_publisher.levellookup import MAX_CHART_JSON_BYTES

    lookup = LevelLookup()
    lookup.session = _ChartSession(
        _ChartResponse(
            b"{}",
            headers={"Content-Length": str(MAX_CHART_JSON_BYTES + 1)},
        )
    )

    data, error = lookup.fetch_chart_json(17776)

    assert data is None
    assert "过大" in error

    lookup.session = _ChartSession(
        _ChartResponse(b"{" + b" " * (MAX_CHART_JSON_BYTES + 1) + b"}")
    )
    data, error = lookup.fetch_chart_json(17776)

    assert data is None
    assert "过大" in error


class _BatchLookup:
    """批量绑定 worker 的替身：按 query 返回候选，并记下查询顺序与 limit。"""

    def __init__(self, mapping=None, error_queries=()):
        self.mapping = dict(mapping or {})
        self.error_queries = set(error_queries)
        self.calls = []

    def search(self, query, limit=100, *, cancel_event=None):
        self.calls.append((query, limit))
        if query in self.error_queries:
            raise RuntimeError("网络请求失败")
        return list(self.mapping.get(query, []))


def _batch_target(**overrides):
    target = {
        "key": "folder:a",
        "name": "Time Leaper",
        "bpm": 350.0,
        "tilecount": 2604,
        "midspin_count": 25,
        "auto_tile_count": 0,
        "playable_hits": 2604,
        "numeric_ready": True,
        "numeric_missing": [],
    }
    target.update(overrides)
    return target


def _tuf_level(level_id=10808, song="Time Leaper", tilecount=2604):
    return LevelInfo.from_tuf(
        {
            "id": level_id,
            "song": song,
            "bpm": 350,
            "tilecount": tilecount,
            "midspinCount": 25,
            "autoTileCount": 0,
        }
    )


def _run_batch_worker(monkeypatch, lookup, targets):
    from adofai_publisher import workers

    monkeypatch.setattr(workers, "LevelLookup", lambda: lookup)
    worker = workers.BatchLevelLookupWorker(targets)
    payloads = []
    finished = []
    worker.progress.connect(lambda key, payload: payloads.append((key, payload)))
    worker.finished.connect(finished.append)
    worker.run()
    return payloads, finished


def test_batch_worker_queries_numbers_first_with_limit_100(monkeypatch):
    lookup = _BatchLookup(
        {
            "bpm=350, tilecount=2604": [_tuf_level()],
            "bpm=350": [_tuf_level(level_id=2, tilecount=2000)],
        }
    )

    payloads, finished = _run_batch_worker(
        monkeypatch, lookup, [_batch_target()]
    )

    assert lookup.calls == [("bpm=350, tilecount=2604", 100)]
    assert finished == [1]
    assert len(payloads) == 1
    key, payload = payloads[0]
    assert key == "folder:a"
    assert payload[0]["tuf_id"] == 10808
    # payload 要带四元组和 raw，对话框靠 raw 判断字段是否存在。
    assert payload[0]["tilecount"] == 2604
    assert payload[0]["midspin_count"] == 25
    assert payload[0]["auto_tile_count"] == 0
    assert payload[0]["raw"]["midspinCount"] == 25
    assert payload[0]["raw"]["autoTileCount"] == 0


def test_batch_worker_falls_back_to_bpm_then_name(monkeypatch):
    lookup = _BatchLookup({"Time Leaper": [_tuf_level()]})

    payloads, finished = _run_batch_worker(
        monkeypatch, lookup, [_batch_target()]
    )

    assert lookup.calls == [
        ("bpm=350, tilecount=2604", 100),
        ("bpm=350", 100),
        ("Time Leaper", 5),
    ]
    assert finished == [1]
    assert payloads[0][1][0]["tuf_id"] == 10808


def test_batch_worker_skips_numeric_queries_when_not_ready(monkeypatch):
    lookup = _BatchLookup({"Time Leaper": [_tuf_level()]})

    payloads, _finished = _run_batch_worker(
        monkeypatch,
        lookup,
        [_batch_target(numeric_ready=False, numeric_missing=["可击物量"])],
    )

    assert lookup.calls == [("Time Leaper", 5)]


def test_batch_worker_treats_query_errors_as_empty(monkeypatch):
    lookup = _BatchLookup(
        {"bpm=350": [_tuf_level()]},
        error_queries=("bpm=350, tilecount=2604",),
    )

    payloads, finished = _run_batch_worker(
        monkeypatch, lookup, [_batch_target()]
    )

    assert lookup.calls == [
        ("bpm=350, tilecount=2604", 100),
        ("bpm=350", 100),
    ]
    assert finished == [1]
    assert payloads[0][1][0]["tuf_id"] == 10808


def test_batch_worker_cancel_before_run_skips_all_queries(monkeypatch):
    from adofai_publisher import workers

    lookup = _BatchLookup({"bpm=350": [_tuf_level()]})
    monkeypatch.setattr(workers, "LevelLookup", lambda: lookup)
    worker = workers.BatchLevelLookupWorker([_batch_target()])
    payloads = []
    finished = []
    cancelled = []
    worker.progress.connect(lambda key, payload: payloads.append(key))
    worker.finished.connect(finished.append)
    worker.cancelled.connect(cancelled.append)

    worker.cancel()
    worker.run()

    assert lookup.calls == []
    assert payloads == []
    assert finished == []
    assert cancelled == [0]
