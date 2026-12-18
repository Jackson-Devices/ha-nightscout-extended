"""Nightscout read contracts exercised through the aiohttp request boundary."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from urllib.parse import quote

import aiohttp
import pytest

from .standalone_nightscout import api

ORIGIN = "https://nightscout.example.invalid"
SUBJECT = " / ".join(("example", "reader"))
STATUS = "/api/v1/status.json"
PROBE = "/api/v2/properties/bgnow"
EXCHANGE = "/api/v2/authorization/request/" + quote(SUBJECT, safe="")
VERSION = "/api/v3/version"
PROPERTIES = f"/api/v2/properties/{api.PROPERTIES}"
LEGACY_TREATMENTS = "/api/v1/treatments.json"
TREATMENTS = "/api/v3/treatments"
ENTRIES = "/api/v3/entries"
NOW = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
START = NOW - timedelta(hours=1)
END = NOW + timedelta(hours=1)


@dataclass
class Reply:
    path: str
    body: object = None
    status: int = 200
    request_error: Exception | None = None
    json_error: ValueError | None = None

    async def json(self, *, content_type):
        assert content_type is None
        if self.json_error is not None:
            raise self.json_error
        return self.body


@dataclass
class Request:
    path: str
    params: dict[str, str] | None
    headers: dict[str, str]


class Session:
    """Script endpoint replies and capture complete requests as aiohttp receives them."""

    def __init__(self, *replies):
        self.replies = deque(replies)
        self.requests = []

    @asynccontextmanager
    async def get(self, url, *, headers, params, timeout, allow_redirects):
        assert str(url.origin()) == ORIGIN
        assert headers["Accept"] == "application/json"
        assert timeout.total == 20
        assert allow_redirects is False
        path = url.raw_path
        self.requests.append(Request(path, params, headers))
        assert self.replies, f"Unexpected request to {path}"
        reply = self.replies.popleft()
        assert reply.path == path
        if reply.request_error is not None:
            raise reply.request_error
        yield reply


def legacy_status():
    return [Reply(STATUS, {"settings": {"units": "mg/dL"}}), Reply(PROBE, {})]


def v3_payload(result):
    return {"status": 200, "result": result}


def bearer_name(number):
    return "-".join(("example", "bearer", str(number)))


def exchange(number, *, expires=20):
    return Reply(EXCHANGE, {"token": bearer_name(number), "iat": 1, "exp": expires})


def v3_status():
    return [*legacy_status(), Reply(VERSION, v3_payload({"apiVersion": "3.0"})), exchange(1)]


def client_for(session, credential=SUBJECT, *, mode="auto"):
    return api.NightscoutClient(session, ORIGIN + "/", credential, api_version=mode)


def request_paths(session):
    assert not session.replies
    return [request.path for request in session.requests]


def auth_headers(session, path):
    return [request.headers.get("Authorization") for request in session.requests if request.path == path]


def bearer_header(number):
    return f"Bearer {bearer_name(number)}"


def read_treatments(client, *, limit=1000):
    return client.async_get_treatments(START, END, limit)


def test_client_rejects_unknown_read_mode():
    with pytest.raises(ValueError, match="Unsupported Nightscout read API"):
        client_for(Session(), mode="v4")


@pytest.mark.parametrize(("mode", "credential"), [("auto", None), ("v1", SUBJECT), ("v2", SUBJECT)])
def test_legacy_selection_keeps_reads_on_legacy_endpoints(mode, credential):
    session = Session(
        *legacy_status(),
        Reply(LEGACY_TREATMENTS, [{"_id": "meal", "created_at": "2026-02-01T12:00:00Z", "carbs": 6.25}]),
    )
    client = client_for(session, credential, mode=mode)

    async def read():
        assert await client.async_get_status() == {"settings": {"units": "mg/dL"}}
        return await read_treatments(client)

    rows = asyncio.run(read())
    assert [(row.uid, row.time, row.carbs) for row in rows] == [("meal", NOW, 6.25)]
    assert not client.uses_v3
    assert request_paths(session) == [STATUS, PROBE, LEGACY_TREATMENTS]
    for request in session.requests:
        assert "api-secret" not in request.headers
        assert request.params.get("token") == credential


def test_secret_fallback_retries_both_status_routes_and_sticks():
    session = Session(*legacy_status()[:1], Reply(PROBE, status=401), *legacy_status(), *legacy_status())
    client = client_for(session)

    async def read():
        await client.async_get_status()
        return await client.async_get_status()

    assert asyncio.run(read()) == {"settings": {"units": "mg/dL"}}
    assert request_paths(session) == [STATUS, PROBE] * 3
    assert not client.uses_v3
    for request in session.requests[:2]:
        assert request.params == {"token": SUBJECT}
        assert "api-secret" not in request.headers
    expected_digest = hashlib.sha1(SUBJECT.encode()).hexdigest()
    for request in session.requests[2:]:
        assert request.params == {}
        assert request.headers["api-secret"] == expected_digest


@pytest.mark.parametrize("credential", [None, SUBJECT])
def test_status_reports_original_auth_rejection(credential):
    fallback = [Reply(STATUS, status=401)] if credential else []
    session = Session(Reply(STATUS, status=403), *fallback)
    with pytest.raises(api.NightscoutAuthError) as result:
        asyncio.run(client_for(session, credential).async_get_status())
    assert result.value.status == 403
    assert request_paths(session) == [STATUS] * (2 if credential else 1)


@pytest.mark.parametrize("credential", [None, SUBJECT])
def test_required_v3_refuses_anonymous_and_secret_auth(credential):
    fallback = [Reply(STATUS, status=401)] if credential else []
    session = Session(*fallback, *legacy_status())
    with pytest.raises(api.NightscoutAuthError, match="requires a readable subject"):
        asyncio.run(client_for(session, credential, mode="v3").async_get_status())
    assert request_paths(session) == [STATUS] * (2 if credential else 1) + [PROBE]


@pytest.mark.parametrize(("reply", "error", "message"), [
    (Reply(STATUS, status=302), api.NightscoutConnectionError, "redirected"),
    (Reply(STATUS, status=503), api.NightscoutConnectionError, "HTTP 503"),
    (Reply(STATUS, json_error=ValueError()), api.NightscoutResponseError, "Not JSON"),
    (Reply(STATUS, request_error=aiohttp.ClientConnectionError()), api.NightscoutConnectionError, "Request failed"),
    (Reply(STATUS, request_error=TimeoutError()), api.NightscoutConnectionError, "Request failed"),
    (Reply(STATUS, []), api.NightscoutStatusError, "Unexpected"),
    (Reply(STATUS, {"settings": []}), api.NightscoutStatusError, "Unexpected"),
])
def test_status_transport_failures_have_specific_types(reply, error, message):
    session = Session(reply)
    with pytest.raises(error, match=message) as result:
        asyncio.run(client_for(session).async_get_status())
    assert type(result.value) is error
    assert request_paths(session) == [STATUS]


@pytest.mark.parametrize(("path", "status"), [(VERSION, 404), (EXCHANGE, 405), (EXCHANGE, 401)])
def test_auto_downgrades_only_when_v3_unavailable(path, status):
    lead = [Reply(VERSION, v3_payload({"apiVersion": "3.0"}))] if path == EXCHANGE else []
    session = Session(*legacy_status(), *lead, Reply(path, status=status), Reply(LEGACY_TREATMENTS, []))
    client = client_for(session)

    async def read():
        await client.async_get_status()
        return await read_treatments(client)

    assert asyncio.run(read()) == []
    assert not client.uses_v3
    assert request_paths(session) == [STATUS, PROBE, *(reply.path for reply in lead), path, LEGACY_TREATMENTS]
    assert session.requests[-1].params["token"] == SUBJECT


@pytest.mark.parametrize("version", [3, "2.0"])
def test_auto_rejects_an_incompatible_advertised_version(version):
    session = Session(*legacy_status(), Reply(VERSION, v3_payload({"apiVersion": version})))
    with pytest.raises(api.NightscoutConnectionError, match="Unexpected API version"):
        asyncio.run(client_for(session).async_get_status())
    assert request_paths(session) == [STATUS, PROBE, VERSION]


@pytest.mark.parametrize(("path", "mode", "status", "error"), [
    (VERSION, "auto", 500, api.NightscoutConnectionError),
    (EXCHANGE, "auto", 403, api.NightscoutAuthError),
    (EXCHANGE, "v3", 404, api.NightscoutConnectionError),
])
def test_v3_mode_selection_propagates_transport_failure(path, mode, status, error):
    lead = [Reply(VERSION, v3_payload({"apiVersion": "3.0"}))] if path == EXCHANGE else []
    session = Session(*legacy_status(), *lead, Reply(path, status=status))
    with pytest.raises(error) as result:
        asyncio.run(client_for(session, mode=mode).async_get_status())
    assert result.value.status == status
    assert SUBJECT not in str(result.value)
    assert quote(SUBJECT, safe="") not in str(result.value)
    assert request_paths(session) == [STATUS, PROBE, *(reply.path for reply in lead), path]


@pytest.mark.parametrize("body", [
    [],
    {"iat": 1, "exp": 20},
    {"token": "", "iat": 1, "exp": 20},
    {"token": "with whitespace", "iat": 1, "exp": 20},
    {"token": bearer_name(1), "iat": True, "exp": 20},
    {"token": bearer_name(1), "iat": 1, "exp": "20"},
    {"token": bearer_name(1), "iat": float("nan"), "exp": 20},
    {"token": bearer_name(1), "iat": 1, "exp": float("inf")},
    {"token": bearer_name(1), "iat": 20, "exp": 20},
])
def test_invalid_exchange_response_never_enables_v3(body):
    session = Session(*legacy_status(), Reply(VERSION, v3_payload({"apiVersion": "3.0"})), Reply(EXCHANGE, body))
    client = client_for(session)
    with pytest.raises(api.NightscoutConnectionError, match="Unexpected response from Nightscout authorization"):
        asyncio.run(client.async_get_status())
    assert not client.uses_v3
    assert request_paths(session) == [STATUS, PROBE, VERSION, EXCHANGE]


def test_successful_mode_selection_reuses_bearer_until_exact_expiry(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(api, "time", lambda: clock[0])
    empty = Reply(TREATMENTS, v3_payload([]))
    session = Session(*v3_status(), *legacy_status(), empty, empty, exchange(2, expires=30), empty, empty)
    client = client_for(session)

    async def read():
        await client.async_get_status()
        await client.async_get_status()
        assert await read_treatments(client) == []
        clock[0] = 20.0
        assert await read_treatments(client) == []

    asyncio.run(read())
    assert client.uses_v3
    assert request_paths(session) == [
        STATUS, PROBE, VERSION, EXCHANGE, STATUS, PROBE, TREATMENTS, TREATMENTS, EXCHANGE, TREATMENTS, TREATMENTS,
    ]
    assert auth_headers(session, TREATMENTS) == [bearer_header(1)] * 2 + [bearer_header(2)] * 2
    for request in session.requests:
        if request.path in (VERSION, EXCHANGE):
            assert request.params is None
            assert request.headers == {"Accept": "application/json"}
        if request.path == TREATMENTS:
            assert "token" not in request.params
            assert "api-secret" not in request.headers


def test_exchange_returning_an_expired_replacement_never_reaches_collection(monkeypatch):
    monkeypatch.setattr(api, "time", lambda: 20.0)
    session = Session(*v3_status(), exchange(2, expires=20))
    client = client_for(session)

    async def read():
        await client.async_get_status()
        await read_treatments(client)

    with pytest.raises(api.NightscoutConnectionError, match="returned an expired token"):
        asyncio.run(read())
    assert request_paths(session) == [STATUS, PROBE, VERSION, EXCHANGE, EXCHANGE]


@pytest.mark.parametrize("retry_status", [200, 401, 403])
def test_unauthorized_collection_refreshes_once_and_discards_a_rejected_bearer(monkeypatch, retry_status):
    monkeypatch.setattr(api, "time", lambda: 10.0)
    empty = Reply(TREATMENTS, v3_payload([]))
    next_read = [empty] if retry_status == 200 else [empty, empty]
    renewal = [exchange(3)] if retry_status == 401 else []
    session = Session(
        *v3_status(), Reply(TREATMENTS, status=401), exchange(2),
        Reply(TREATMENTS, v3_payload([]), status=retry_status), *renewal, *next_read,
    )
    client = client_for(session)

    async def read():
        await client.async_get_status()
        if retry_status != 200:
            with pytest.raises(api.NightscoutAuthError) as result:
                await read_treatments(client)
            assert result.value.status == retry_status
        assert await read_treatments(client) == []

    asyncio.run(read())
    trailing = {200: [2], 401: [3, 3], 403: [2, 2]}[retry_status]
    assert auth_headers(session, TREATMENTS) == [bearer_header(number) for number in [1, 2, *trailing]]
    assert request_paths(session)[4:] == [
        TREATMENTS, EXCHANGE, TREATMENTS, *[EXCHANGE for _ in renewal], *[TREATMENTS for _ in next_read],
    ]


def test_forbidden_collection_does_not_refresh_an_unexpired_bearer(monkeypatch):
    monkeypatch.setattr(api, "time", lambda: 10.0)
    session = Session(*v3_status(), Reply(TREATMENTS, status=403))
    client = client_for(session)

    async def read():
        await client.async_get_status()
        await read_treatments(client)

    with pytest.raises(api.NightscoutAuthError) as result:
        asyncio.run(read())
    assert result.value.status == 403
    assert request_paths(session) == [STATUS, PROBE, VERSION, EXCHANGE, TREATMENTS]


def run_v3_treatments(monkeypatch, *replies, limit):
    monkeypatch.setattr(api, "time", lambda: 10.0)
    session = Session(*v3_status(), *replies)
    client = client_for(session)

    async def read():
        await client.async_get_status()
        return await read_treatments(client, limit=limit)

    return session, read


def page_requests(session):
    assert not session.replies
    return [
        (request.params["sort$desc"], int(request.params["skip"]), int(request.params["limit"]))
        for request in session.requests if request.path in (TREATMENTS, ENTRIES)
    ]


def treatment_row(index):
    return {"identifier": f"meal-{index}", "date": int(NOW.timestamp() * 1000) - index, "carbs": 6.25}


def limit_rejection():
    return Reply(TREATMENTS, {"message": "Parameter limit out of tolerance"}, status=400)


@pytest.mark.parametrize("overflow", [False, True])
def test_collection_pages_reduce_first_limit_and_probe_the_production_bound(monkeypatch, overflow):
    pages = [Reply(TREATMENTS, v3_payload([treatment_row(i), treatment_row(i + 1)])) for i in range(0, 200, 2)]
    probe = Reply(TREATMENTS, v3_payload([treatment_row(200)] if overflow else []))
    created_at = [] if overflow else [Reply(TREATMENTS, v3_payload([]))]
    session, read = run_v3_treatments(monkeypatch, limit_rejection(), *pages, probe, *created_at, limit=4)
    if overflow:
        with pytest.raises(api.NightscoutConnectionError, match="Collection paging bound exceeded"):
            asyncio.run(read())
    else:
        rows = asyncio.run(read())
        assert [row.uid for row in rows] == [f"meal-{i}" for i in range(199, -1, -1)]
        assert rows[-1].time == NOW
        assert rows[-1].carbs == 6.25
    trailing = [] if overflow else [("created_at", 0, 4)]
    assert page_requests(session) == [
        ("date", 0, 4), *(("date", i, 2) for i in range(0, 200, 2)), ("date", 200, 1), *trailing,
    ]


@pytest.mark.parametrize("already_paging", [False, True])
def test_page_limit_cannot_shrink_at_one_row_or_after_progress(monkeypatch, already_paging):
    first_page = [Reply(TREATMENTS, v3_payload([treatment_row(0), treatment_row(1)]))] if already_paging else []
    limit = 2 if already_paging else 1
    session, read = run_v3_treatments(monkeypatch, *first_page, limit_rejection(), limit=limit)
    with pytest.raises(api.NightscoutConnectionError, match="page limit rejected") as result:
        asyncio.run(read())
    assert result.value.status == 400
    assert page_requests(session) == [("date", i, limit) for i in ([0, 2] if already_paging else [0])]


@pytest.mark.parametrize(("reply", "message"), [
    (Reply(TREATMENTS, v3_payload([{}, {}])), "Invalid collection page"),
    (Reply(TREATMENTS, v3_payload([False])), "Invalid collection page"),
    (Reply(TREATMENTS, {"message": "Malformed query"}, status=400), "HTTP 400"),
    (Reply(TREATMENTS, status=400, json_error=ValueError()), "HTTP 400"),
])
def test_invalid_collection_responses_fail_without_reinterpreting_them_as_empty(monkeypatch, reply, message):
    session, read = run_v3_treatments(monkeypatch, reply, limit=1)
    with pytest.raises(api.NightscoutConnectionError, match=message):
        asyncio.run(read())
    assert page_requests(session) == [("date", 0, 1)]


def test_nonpositive_page_limit_rejects_before_request(monkeypatch):
    session, read = run_v3_treatments(monkeypatch, limit=0)
    with pytest.raises(api.NightscoutConnectionError, match="Invalid page limit"):
        asyncio.run(read())
    assert request_paths(session) == [STATUS, PROBE, VERSION, EXCHANGE]


def entry(when, value=155.25, **extra):
    return {"date": int(when.timestamp() * 1000), "sgv": value, **extra}


def run_v3_data(monkeypatch, bgnow, entries):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return NOW

    monkeypatch.setattr(api, "datetime", FixedDatetime)
    monkeypatch.setattr(api, "time", lambda: 10.0)
    session = Session(
        *v3_status(), Reply(PROPERTIES, {"bgnow": bgnow, "delta": {"mgdl": 2, "display": "+2"}}),
        Reply(ENTRIES, v3_payload(entries)),
        Reply(TREATMENTS, v3_payload([])), Reply(TREATMENTS, v3_payload([])),
    )
    client = client_for(session)

    async def read():
        await client.async_get_status()
        return await client.async_get_data()

    result = asyncio.run(read())
    assert request_paths(session) == [STATUS, PROBE, VERSION, EXCHANGE, PROPERTIES, ENTRIES, TREATMENTS, TREATMENTS]
    assert session.requests[5].params["sort$desc"] == "date"
    assert result.treatments == []
    return result, session.requests[5].params["date$lte"]


@pytest.mark.parametrize("corroborated", [False, True])
def test_v3_current_reading_accepts_only_corroborated_future_reading(monkeypatch, corroborated):
    future = NOW + timedelta(seconds=30)
    bgnow = {"last": 152.125, "mills": entry(future)["date"]}
    entries = [
        entry(NOW - timedelta(minutes=5)),
        entry(future + timedelta(seconds=1), 152.125),
        entry(future, 152.125 if corroborated else 153),
        entry(NOW + timedelta(seconds=20), 152.125),
        entry(NOW, 199, isValid=False),
        {"sgv": 199},
        entry(NOW, 0),
        entry(NOW - timedelta(days=3)),
        entry(NOW - timedelta(seconds=1), 156.375, direction="singleup"),
    ]
    result, upper = run_v3_data(monkeypatch, bgnow, entries)
    assert upper == "2026-02-01T12:00:30.000Z"
    if corroborated:
        assert (result.glucose, result.glucose_time, result.delta) == (152.125, future, 2)
    else:
        when = NOW - timedelta(seconds=1)
        assert (result.glucose, result.glucose_time, result.direction) == (156.375, when, "SingleUp")
        assert result.delta is None
    assert (result.alarm_glucose, result.alarm_glucose_time) == (result.glucose, result.glucose_time)


@pytest.mark.parametrize("old_rows", [False, True])
def test_v3_reading_is_unknown_when_collection_is_empty_or_only_stale(monkeypatch, old_rows):
    # At exactly one minute of skew, bgnow cannot move the V3 query's upper bound.
    bgnow = {"last": 150, "mills": entry(NOW + timedelta(minutes=1))["date"]} if old_rows else {}
    entries = [entry(NOW - timedelta(days=2, milliseconds=1))] if old_rows else []
    result, upper = run_v3_data(monkeypatch, bgnow, entries)
    assert upper == "2026-02-01T12:00:00.000Z"
    assert result.glucose is None and result.glucose_time is None
    assert result.alarm_glucose is None and result.alarm_glucose_time is None
    assert result.delta is None
