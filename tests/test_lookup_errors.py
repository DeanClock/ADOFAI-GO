import threading

import pytest
import requests

from adofai_publisher import levellookup
from adofai_publisher.levellookup import (
    LevelLookup,
    LookupCancelled,
    LookupConfigurationError,
    LookupError,
)
from adofai_publisher.lookup_transport import (
    TransportCancelled,
    TransportConfigurationError,
    TransportError,
)


RESPONSE_ERROR_TEXT = "TUF 返回了无法解析的数据"


class _Response:
    def __init__(self, payload=None, *, status_code=200, json_error=None):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class _Session:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.outcomes:
            raise AssertionError("unexpected synthetic request")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _FailingTransport:
    def __init__(self, error):
        self.error = error
        self.calls = []

    def get(self, *args):
        self.calls.append(args)
        raise self.error


def _lookup_with(outcomes):
    lookup = LevelLookup()
    session = _Session(outcomes)
    lookup.session = session
    return lookup, session


def _expect_error(name, text, action):
    with pytest.raises(LookupError) as caught:
        action()
    error_type = getattr(levellookup, name, None)
    assert error_type is not None, f"missing exception type {name}"
    assert type(caught.value) is error_type
    assert str(caught.value) == text
    return caught.value


@pytest.mark.parametrize(
    "name",
    ("LookupNetworkError", "LookupServerError", "LookupResponseError"),
)
def test_lookup_failure_types_are_lookup_error_subclasses(name):
    error_type = getattr(levellookup, name, None)

    assert error_type is not None
    assert error_type is not LookupError
    assert issubclass(error_type, LookupError)


@pytest.mark.parametrize(
    "error",
    (
        requests.ConnectionError("synthetic connection failure"),
        requests.Timeout("synthetic timeout"),
        requests.exceptions.SSLError("synthetic tls failure"),
    ),
    ids=("connection", "timeout", "tls"),
)
def test_request_exception_raises_network_error_with_original_text(error):
    lookup, session = _lookup_with([error])

    caught = _expect_error(
        "LookupNetworkError",
        f"网络请求失败：{error}",
        lambda: lookup.search("synthetic"),
    )

    assert caught.__cause__ is error
    assert len(session.calls) == 1


def test_cancelable_transport_error_raises_network_error():
    lookup, session = _lookup_with([])
    transport = _FailingTransport(TransportError("搜索请求超时"))
    lookup._cancelable_transport = transport

    _expect_error(
        "LookupNetworkError",
        "搜索请求超时",
        lambda: lookup.search("synthetic", cancel_event=threading.Event()),
    )

    assert len(transport.calls) == 1
    assert session.calls == []


@pytest.mark.parametrize(
    ("internal", "public_name", "text"),
    (
        (TransportCancelled("synthetic cancelled"), "LookupCancelled", "搜索已停止"),
        (
            TransportConfigurationError("代理地址或端口无效"),
            "LookupConfigurationError",
            "代理地址或端口无效",
        ),
    ),
    ids=("cancelled", "configuration"),
)
def test_cancelable_transport_does_not_swallow_cancel_or_configuration(
    internal, public_name, text
):
    lookup, session = _lookup_with([])
    lookup._cancelable_transport = _FailingTransport(internal)

    _expect_error(
        public_name,
        text,
        lambda: lookup.search("synthetic", cancel_event=threading.Event()),
    )

    assert session.calls == []


@pytest.mark.parametrize(
    ("internal", "public_name", "text"),
    (
        (TransportCancelled("synthetic cancelled"), "LookupCancelled", "搜索已停止"),
        (
            TransportConfigurationError("代理地址或端口无效"),
            "LookupConfigurationError",
            "代理地址或端口无效",
        ),
    ),
    ids=("cancelled", "configuration"),
)
def test_numeric_query_does_not_swallow_cancel_or_configuration(
    internal, public_name, text
):
    lookup, session = _lookup_with([])
    transport = _FailingTransport(internal)
    lookup._cancelable_transport = transport

    _expect_error(
        public_name,
        text,
        lambda: lookup.search("123", cancel_event=threading.Event()),
    )

    assert len(transport.calls) == 1
    assert session.calls == []


@pytest.mark.parametrize("status", (400, 404, 429, 500, 503))
def test_non_200_raises_server_error_with_original_status_text(status):
    lookup, _session = _lookup_with([_Response({"results": []}, status_code=status)])

    _expect_error(
        "LookupServerError",
        f"TUF 返回 {status}",
        lambda: lookup.search("synthetic"),
    )


@pytest.mark.parametrize(
    "error",
    (
        ValueError("synthetic invalid json"),
        requests.exceptions.JSONDecodeError("synthetic invalid json", "synthetic", 0),
    ),
    ids=("value-error", "requests-json-error"),
)
def test_json_parse_error_raises_response_error_with_original_text(error):
    lookup, _session = _lookup_with([_Response(json_error=error)])

    caught = _expect_error(
        "LookupResponseError",
        RESPONSE_ERROR_TEXT,
        lambda: lookup.search("synthetic"),
    )

    assert caught.__cause__ is error


@pytest.mark.parametrize(
    "payload",
    (None, [], ["results"], "synthetic", 42, True),
    ids=("null", "list", "string-list", "string", "number", "boolean"),
)
def test_non_object_payload_raises_response_error(payload):
    lookup, _session = _lookup_with([_Response(payload)])

    _expect_error(
        "LookupResponseError",
        RESPONSE_ERROR_TEXT,
        lambda: lookup.search("synthetic"),
    )


@pytest.mark.parametrize(
    "payload",
    (
        {},
        {"results": None},
        {"results": {}},
        {"results": {"0": {"id": 1, "song": "Synthetic"}}},
        {"results": "[]"},
        {"results": 0},
        {"results": 1},
        {"results": True},
    ),
    ids=(
        "missing",
        "null",
        "empty-object",
        "object-with-item",
        "string",
        "zero",
        "one",
        "boolean",
    ),
)
def test_non_list_results_raise_response_error_instead_of_empty(payload):
    lookup, _session = _lookup_with([_Response(payload)])

    _expect_error(
        "LookupResponseError",
        RESPONSE_ERROR_TEXT,
        lambda: lookup.search("synthetic"),
    )


@pytest.mark.parametrize(
    "results",
    (
        [None],
        ["synthetic"],
        [17],
        [[]],
        [{"id": 1, "song": "Synthetic"}, "malformed"],
        ["malformed", {"id": 1, "song": "Synthetic"}],
    ),
    ids=(
        "null",
        "string",
        "number",
        "list",
        "valid-then-invalid",
        "invalid-then-valid",
    ),
)
def test_non_object_candidate_raises_response_error_instead_of_skipping(results):
    lookup, _session = _lookup_with([_Response({"results": results})])

    _expect_error(
        "LookupResponseError",
        RESPONSE_ERROR_TEXT,
        lambda: lookup.search("synthetic"),
    )


@pytest.mark.parametrize(
    "bad_candidate",
    (
        {"id": 1, "song": "Synthetic", "autoTileCount": "not-a-number"},
        {"id": 1, "song": "Synthetic", "artists": ["not-an-object"]},
        {"id": 1, "song": "Synthetic", "midspinCount": {"not": "an-integer"}},
    ),
    ids=("invalid-int-field", "invalid-artist-item", "invalid-type-field"),
)
def test_malformed_candidate_conversion_raises_response_error(bad_candidate):
    valid = {"id": 1, "song": "Valid Synthetic"}
    lookup, _session = _lookup_with(
        [_Response({"results": [valid, bad_candidate]})]
    )

    _expect_error(
        "LookupResponseError",
        RESPONSE_ERROR_TEXT,
        lambda: lookup.search("synthetic"),
    )


@pytest.mark.parametrize("bad", [
    {}, {"id": True}, {"id": -1}, {"id": 1.2}, {"id": "0"}, {"id": "bad"},
    {"id": 1, "song": ["bad"]}, {"level": {"id": 1, "difficulty": {"name": [1]}}},
])
def test_invalid_candidate_identity_and_display_fields(bad):
    lookup, _ = _lookup_with([_Response({"results": [bad]})])
    with pytest.raises(levellookup.LookupResponseError):
        lookup.search("synthetic")


def test_valid_empty_results_stay_empty():
    lookup, session = _lookup_with([_Response({"results": []})])

    assert lookup.search("synthetic", limit=7) == []
    assert len(session.calls) == 1
    assert session.calls[0][1]["params"] == {"query": "synthetic", "limit": 7}


def test_valid_candidates_are_still_parsed():
    lookup, _session = _lookup_with(
        [
            _Response(
                {
                    "results": [
                        {"id": 17, "song": "Synthetic One"},
                        {"id": 18, "song": "Synthetic Two", "bpm": 180},
                    ]
                }
            )
        ]
    )

    results = lookup.search("synthetic")

    assert [item.tuf_id for item in results] == [17, 18]
    assert [item.song for item in results] == ["Synthetic One", "Synthetic Two"]


def test_fallback_search_propagates_typed_failure_without_next_candidate():
    lookup, session = _lookup_with([_Response({}, status_code=503)])

    _expect_error(
        "LookupServerError",
        "TUF 返回 503",
        lambda: lookup.search_with_fallback("Synthetic (suite)"),
    )

    assert len(session.calls) == 1


def test_numeric_query_returns_detail_without_list_request():
    lookup, session = _lookup_with(
        [_Response({"level": {"id": 123, "song": "Synthetic Detail"}})]
    )

    results = lookup.search("123", limit=7)

    assert [item.tuf_id for item in results] == [123]
    assert [item.song for item in results] == ["Synthetic Detail"]
    assert len(session.calls) == 1
    assert session.calls[0][0] == f"{levellookup.BASE_URL}/v2/database/levels/123"
    assert "params" not in session.calls[0][1]


def test_numeric_query_missing_detail_falls_back_to_list_search():
    lookup, session = _lookup_with(
        [
            _Response({}, status_code=404),
            _Response({"results": [{"id": 17, "song": "Synthetic List Hit"}]}),
        ]
    )

    results = lookup.search("123", limit=7)

    assert [item.tuf_id for item in results] == [17]
    assert len(session.calls) == 2
    assert session.calls[0][0] == f"{levellookup.BASE_URL}/v2/database/levels/123"
    assert session.calls[1][0] == f"{levellookup.BASE_URL}/v2/database/levels"
    assert session.calls[1][1]["params"] == {"query": "123", "limit": 7}


def test_numeric_query_detail_network_failure_falls_back_to_list_search():
    lookup, session = _lookup_with(
        [
            requests.ConnectionError("synthetic detail unavailable"),
            _Response({"results": [{"id": 17, "song": "Synthetic List Hit"}]}),
        ]
    )

    results = lookup.search("123", limit=7)

    assert [item.tuf_id for item in results] == [17]
    assert len(session.calls) == 2


def test_numeric_query_reports_list_network_failure_with_typed_error():
    lookup, session = _lookup_with(
        [
            requests.ConnectionError("synthetic detail unavailable"),
            requests.ConnectionError("synthetic list unavailable"),
        ]
    )

    _expect_error(
        "LookupNetworkError",
        "网络请求失败：synthetic list unavailable",
        lambda: lookup.search("123", limit=7),
    )

    assert len(session.calls) == 2
