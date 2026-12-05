"""Exercise SGV snapshot and change contracts through the wire reader."""

import asyncio
from collections import deque

import pytest

from .test_sgv_source import BASE, _Client, _entry, _result, api, wire


class _ScriptedClient(_Client):
    """Return wire packets that the dataset-backed server would filter out."""

    def __init__(self, *replies, v3=True):
        super().__init__(v3=v3)
        self.replies = deque(replies)

    def _take_reply(self, path, query):
        self.calls.append((path, query))
        assert self.replies, f"Unexpected wire request: {path} {query}"
        reply = self.replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def _protected_v3(self, path, query):
        return self._take_reply(path, query)

    async def _get(self, path, query):
        return self._take_reply(path, query)


def test_snapshot_keeps_latest_stamped_reading_and_history_reports_tombstone():
    client = _Client()
    latest = _entry("sensor", float(BASE), 104.125, srvModified=BASE + 3, direction="Flat")
    tombstone = _entry("removed", BASE, 120, isValid=False, srvModified=BASE + 4)
    client.snapshot = [
        _entry("sensor", BASE, 99, srvModified=BASE),
        _entry("sensor", BASE, 101, srvModified=BASE + 1),
        latest,
        latest.copy(),
        _entry("sensor", BASE, 102, srvModified=BASE + 2),
        _entry("sensor", BASE, 100),
        tombstone,
    ]
    client.history = [tombstone]
    source = wire.NightscoutSGVSource(client)

    assert asyncio.run(source.read_range(BASE, BASE + 1)) == [
        {"id": "sensor", "date": BASE, "sgv": 104.125, "direction": "Flat", "modified": BASE + 3}
    ]
    assert asyncio.run(source.read_changes(BASE)) == (
        [{"id": "removed", "modified": BASE + 4, "deleted": True}],
        BASE + 4,
    )


def test_snapshot_rejects_conflicting_values_at_the_same_storage_version():
    client = _Client()
    client.snapshot = [
        _entry("sensor", BASE, 100, srvModified=BASE + 1),
        _entry("sensor", BASE, 101, srvModified=BASE + 1),
    ]

    with pytest.raises(api.NightscoutConnectionError, match="Conflicting.*snapshot versions"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 1))


@pytest.mark.parametrize("end", [BASE, BASE - 1])
def test_empty_or_reversed_range_returns_empty_without_fetching(end):
    client = _ScriptedClient()
    source = wire.NightscoutSGVSource(client)

    assert asyncio.run(source.read_range(BASE, end)) == []
    assert client.calls == []


@pytest.mark.parametrize(
    ("page", "error"),
    [
        pytest.param({"entries": []}, "Invalid.*range page", id="non-list"),
        pytest.param([_entry("a", BASE), _entry("b", BASE)], "Invalid.*range page", id="over-limit"),
        pytest.param([None], "Unexpected.*range entry", id="non-object-entry"),
        pytest.param([_entry("a", True)], "Invalid.*SGV date", id="boolean-date"),
        pytest.param([_entry("a", str(BASE))], "Invalid.*SGV date", id="string-date"),
        pytest.param([_entry("a", float("nan"))], "Invalid.*SGV date", id="nonfinite-date"),
        pytest.param([_entry("a", BASE - 0.5)], "Out-of-range.*SGV date", id="below-lower"),
        pytest.param([_entry("a", BASE + 10)], "Out-of-range.*SGV date", id="at-upper"),
    ],
)
def test_legacy_rejects_invalid_wire_pages(monkeypatch, page, error):
    monkeypatch.setattr(wire, "_V1_PAGE_SIZE", 1)
    client = _ScriptedClient(page, v3=False)

    with pytest.raises(api.NightscoutConnectionError, match=error):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 10))


def test_legacy_rejects_an_ascending_page():
    client = _ScriptedClient([_entry("early", BASE), _entry("late", BASE + 1)], v3=False)

    with pytest.raises(api.NightscoutConnectionError, match="Unordered.*range page"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 2))


def test_legacy_requeries_a_truncated_page_then_completes_at_the_lower_bound(monkeypatch):
    monkeypatch.setattr(wire, "_V1_PAGE_SIZE", 2)
    monkeypatch.setattr(wire, "_V1_TIE_LIMIT", 4)
    client = _Client(v3=False)
    client.snapshot = [
        _entry("late", BASE + 2, 102.25),
        {"_id": "a", "date": BASE, "sgv": 101},
        _entry("b", BASE, 97),
        _entry("outside", BASE + 10),
    ]

    readings = asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 10))

    assert [(row["id"], row["date"], row["sgv"]) for row in readings] == [
        ("a", BASE, 101.0),
        ("b", BASE, 97.0),
        ("late", BASE + 2, 102.25),
    ]
    assert [
        (query["find[date][$gte]"], query["find[date][$lt]"], query["count"])
        for _, query in client.calls
    ] == [
        (str(BASE), str(BASE + 10), "2"),
        (str(BASE), str(BASE + 1), "2"),
        (str(BASE), str(BASE + 1), "4"),
    ]


@pytest.mark.parametrize("stamp", [True, BASE + 0.5, wire._MIN_HISTORY_MS - 1, wire._MAX_HISTORY_MS + 1])
def test_fence_rejects_invalid_server_clocks(stamp):
    client = _ScriptedClient(_result({"srvDate": stamp}))

    with pytest.raises(api.NightscoutConnectionError, match="Invalid.*server clock"):
        asyncio.run(wire.NightscoutSGVSource(client).change_fence())


def test_fence_propagates_transport_errors_other_than_unsupported_route():
    failure = api.NightscoutConnectionError("server unavailable", status=503)
    source = wire.NightscoutSGVSource(_ScriptedClient(failure))

    with pytest.raises(api.NightscoutConnectionError, match="server unavailable") as caught:
        asyncio.run(source.change_fence())

    assert caught.value.status == 503


@pytest.mark.parametrize("cursor", [True, float(BASE), wire._MIN_HISTORY_MS - 1, wire._MAX_HISTORY_MS + 1])
def test_history_rejects_an_invalid_cursor_before_requesting_it(cursor):
    client = _ScriptedClient()

    with pytest.raises(api.NightscoutConnectionError, match="Invalid.*history cursor"):
        asyncio.run(wire.NightscoutSGVSource(client).read_changes(cursor))

    assert client.calls == []


def test_history_replay_clamps_to_the_minimum_wire_clock():
    minimum = wire._MIN_HISTORY_MS
    client = _Client()
    client.history = [_entry("backfill", minimum - 1, 98.75, srvModified=float(minimum + 1))]

    changes, cursor = asyncio.run(wire.NightscoutSGVSource(client).read_changes(minimum))

    assert changes == [
        {"id": "backfill", "date": minimum - 1, "sgv": 98.75, "direction": None, "modified": minimum + 1}
    ]
    assert cursor == minimum + 1
    assert client.calls[0][0] == f"/api/v3/entries/history/{minimum}"


@pytest.mark.parametrize(
    "page",
    [
        pytest.param(["not an entry"], id="non-object"),
        pytest.param([{"srvModified": BASE + 1}, {"srvModified": BASE + 2}], id="over-limit"),
    ],
)
def test_history_rejects_an_invalid_page_shape(monkeypatch, page):
    monkeypatch.setattr(wire, "_HISTORY_LIMIT", 1)
    source = wire.NightscoutSGVSource(_ScriptedClient(_result(page)))

    with pytest.raises(api.NightscoutConnectionError, match="Invalid.*history page"):
        asyncio.run(source.read_changes(BASE))


@pytest.mark.parametrize(
    "bad_stamp",
    [
        pytest.param(None, id="missing-clock"),
        pytest.param(BASE - 60_000, id="at-exclusive-request-boundary"),
        pytest.param(wire._MAX_HISTORY_MS + 1, id="beyond-maximum-clock"),
        pytest.param(BASE + 1, id="older-than-previous-row"),
    ],
)
def test_history_rejects_invalid_or_non_monotonic_storage_clocks(bad_stamp):
    client = _ScriptedClient(_result([
        _entry("recent", BASE - 5, srvModified=BASE + 2),
        _entry("malformed", BASE, srvModified=bad_stamp),
    ]))

    with pytest.raises(api.NightscoutConnectionError, match="Unordered.*history page"):
        asyncio.run(wire.NightscoutSGVSource(client).read_changes(BASE))


def test_history_conflict_requires_reconciliation_and_retry_replays_the_window():
    client = _Client()
    client.history = [
        _entry("edited", BASE - 2, 105, srvModified=BASE + 1),
        _entry("edited", BASE - 2, 106, srvModified=BASE + 1),
        {"identifier": "removed", "isValid": False, "srvModified": BASE + 2},
    ]
    source = wire.NightscoutSGVSource(client)

    async def check():
        with pytest.raises(wire.SGVReconciliationRequired, match="Conflicting.*history versions"):
            await source.read_changes(BASE)
        client.history.pop(0)
        client.history.insert(0, _entry("delayed", BASE - 10, 98.5, srvModified=BASE - 1))
        changes, cursor = await source.read_changes(BASE)
        assert changes == [
            {"id": "delayed", "date": BASE - 10, "sgv": 98.5, "direction": None, "modified": BASE - 1},
            {"id": "edited", "date": BASE - 2, "sgv": 106.0, "direction": None, "modified": BASE + 1},
            {"id": "removed", "modified": BASE + 2, "deleted": True},
        ]
        assert cursor == BASE + 2

    asyncio.run(check())


@pytest.mark.parametrize(
    ("page_limit", "status", "limits"),
    [(1, 400, ["1"]), (2, 400, ["2", "1"]), (4, 503, ["4", "2"])],
)
def test_history_propagates_terminal_errors_when_probing_server_limit(monkeypatch, page_limit, status, limits):
    monkeypatch.setattr(wire, "_HISTORY_LIMIT", page_limit)
    errors = [api.NightscoutConnectionError("terminal history response", status=status)]
    if len(limits) > 1:
        errors.insert(0, api.NightscoutConnectionError("initial size rejected", status=400))
    client = _ScriptedClient(*errors)

    with pytest.raises(api.NightscoutConnectionError, match="terminal history response") as caught:
        asyncio.run(wire.NightscoutSGVSource(client).read_changes(BASE))

    assert caught.value.status == status
    assert [query["limit"] for _, query in client.calls] == limits


def test_history_paging_budget_requires_reconciliation(monkeypatch):
    monkeypatch.setattr(wire, "_HISTORY_LIMIT", 2)
    monkeypatch.setattr(wire, "_MAX_HISTORY_PAGES", 1)
    client = _Client()
    client.history = [
        _entry("older", BASE - 2, srvModified=BASE + 1),
        _entry("later", BASE - 1, srvModified=BASE + 2),
    ]

    with pytest.raises(wire.SGVReconciliationRequired, match="history paging bound"):
        asyncio.run(wire.NightscoutSGVSource(client).read_changes(BASE))


def test_v3_cohort_rejects_a_different_measurement_timestamp(monkeypatch):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", 2)
    client = _ScriptedClient(
        _result([_entry("a", BASE), _entry("b", BASE)]),
        _result([_entry("elsewhere", BASE + 1)]),
    )

    with pytest.raises(api.NightscoutConnectionError, match="Out-of-range.*timestamp cohort"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 1))


def test_v3_cohort_rejects_a_repeated_logical_id_behind_a_valid_anchor(monkeypatch):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", 2)
    first = _entry("same-id", BASE, _id="storage-a")
    anchor = _entry("anchor", BASE, _id="storage-b")
    repeated = _entry("same-id", BASE, _id="storage-c")
    client = _Client()
    client.snapshot = [first, anchor, repeated]

    with pytest.raises(api.NightscoutConnectionError, match="Repeated source identity.*cohort"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 1))

    assert client.calls[-1][1]["skip"] == "1"


def test_v3_cohort_cannot_establish_completeness_with_one_row_per_page(monkeypatch):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", 1)
    client = _Client()
    client.snapshot = [_entry("first", BASE), _entry("hidden", BASE)]

    with pytest.raises(api.NightscoutConnectionError, match="Cannot overlap.*saturated"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 1))


@pytest.mark.parametrize("page_limit", [1, 2])
def test_v3_does_not_retry_page_limit_at_minimum_size_or_with_an_offset(monkeypatch, page_limit):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", page_limit)
    replies = [
        _result([_entry("a", BASE), _entry("b", BASE)]),
        _result([_entry("a", BASE), _entry("b", BASE)]),
    ] if page_limit > 1 else []
    limit_error = api._V3PageLimitError("server lowered its limit", status=400)
    client = _ScriptedClient(*replies, limit_error)

    with pytest.raises(api._V3PageLimitError, match="server lowered its limit"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 1))

    assert client.calls[-1][1]["skip"] == str(page_limit - 1)
    assert client.calls[-1][1]["limit"] == str(page_limit)
    assert len(client.calls) == len(replies) + 1


def test_v3_compatibility_scan_finishes_after_the_inclusive_lower_cohort(monkeypatch):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", 2)
    client = _Client()
    client.overwrite_date_bounds = True
    client.snapshot = [
        _entry("below", BASE - 1),
        _entry("b", BASE),
        _entry("a", BASE),
        _entry("later", BASE + 1),
    ]

    readings = asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, BASE + 2))

    assert [row["id"] for row in readings] == ["a", "b", "later"]
    assert client.calls[-1][1] == {"date": str(BASE), "sort": "_id", "limit": "2", "skip": "1"}


@pytest.mark.parametrize(
    ("v3", "compatibility", "budget", "end"),
    [
        pytest.param(False, False, 1, BASE + 30, id="legacy-range"),
        pytest.param(True, False, 1, BASE + 30, id="v3-split"),
        pytest.param(True, False, 2, BASE + 1, id="v3-cohort"),
        pytest.param(True, True, 3, BASE + 30, id="v3-compatibility"),
    ],
)
def test_snapshot_paging_budget_fails_instead_of_returning_partial_rows(monkeypatch, v3, compatibility, budget, end):
    monkeypatch.setattr(wire, "_V3_PAGE_SIZE", 2)
    monkeypatch.setattr(wire, "_V1_PAGE_SIZE", 2)
    monkeypatch.setattr(wire, "_MAX_RANGE_PAGES", budget)
    client = _Client(v3=v3)
    client.overwrite_date_bounds = compatibility
    if compatibility:
        client.snapshot = [_entry("below", BASE - 1), _entry("first", BASE + 10), _entry("last", BASE + 20)]
    else:
        client.snapshot = [_entry("first", BASE), _entry("second", BASE), _entry("third", BASE)]

    with pytest.raises(api.NightscoutConnectionError, match="range paging bound"):
        asyncio.run(wire.NightscoutSGVSource(client).read_range(BASE, end))

    assert len(client.calls) == budget
