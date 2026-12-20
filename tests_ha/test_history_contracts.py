"""Exercise SGV history failures and recovery at its storage and source boundaries."""

import asyncio
from datetime import timedelta, timezone
import json
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from homeassistant.util.file import WriteError

from custom_components.nightscout_extended import sgv_history
from custom_components.nightscout_extended.api import NightscoutConnectionError
from custom_components.nightscout_extended.const import DOMAIN
from custom_components.nightscout_extended.sgv_history import SGVHistory
from test_sgv_store import DAY, NOW, NOW_MS, Source, row

HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)
STORED = row("acknowledged", NOW - SECOND, 123.25, NOW_MS - 1)


@pytest.fixture
def entry():
    return uuid4().hex


def storage_path(hass, entry_id):
    return Path(hass.config.path(".storage", f"{DOMAIN}.sgv.{entry_id}"))


async def recent(history):
    return await history.async_range(NOW - HOUR, NOW + SECOND, allow_remote=False)


def values(response):
    return [(reading["id"], reading["sgv"]) for reading in response["readings"]]


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("version", "Unsupported SGV storage version"),
        ("metadata", "Invalid SGV storage metadata"),
        ("duplicate", "Invalid or repeated stored SGV"),
        ("date", "Invalid or repeated stored SGV"),
        ("oversize", "SGV storage size exceeds its limit"),
    ],
)
async def test_restore_rejects_invalid_snapshots_and_can_retry(
    hass, entry, monkeypatch, fault, message
):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    path = storage_path(hass, entry)
    good = await hass.async_add_executor_job(path.read_bytes)
    snapshot = json.loads(good)
    if fault == "version":
        snapshot["version"] += 1
    elif fault == "metadata":
        snapshot["checked"] = snapshot["end"]
    elif fault == "duplicate":
        snapshot["rows"].append(snapshot["rows"][0])
    elif fault == "date":
        snapshot["rows"][0]["date"] = snapshot["end"]
    bad = json.dumps(snapshot).encode()
    if fault == "oversize":
        monkeypatch.setattr(sgv_history, "_FILE_LIMIT", len(good))
        bad = good + b" "

    await hass.async_add_executor_job(path.write_bytes, bad)
    reopened = SGVHistory(hass, entry, source)
    with pytest.raises(NightscoutConnectionError, match="Could not load SGV history") as error:
        await reopened.async_load()
    assert str(error.value.__cause__) == message
    assert reopened.revision is None
    unknown = await recent(reopened)
    assert unknown["status"] == "unavailable"
    assert unknown["as_of"] is None
    assert unknown["readings"] == []

    await hass.async_add_executor_job(path.write_bytes, good)
    restored = await recent(reopened)
    assert restored["status"] == "complete"
    assert restored["missing_ranges"] == []
    assert restored["as_of"] == NOW.isoformat()
    assert values(restored) == [("acknowledged", 123.25)]
    assert reopened.revision == history.revision


class UnfilteredSource(Source):
    """Model a completed upstream report that violates its range contract."""

    async def read_range(self, start, end):
        return self.rows


@pytest.mark.parametrize(
    ("rows", "message", "cap"),
    [
        ([{**STORED, "direction": 1}], "Invalid SGV reading", 2),
        ([{**STORED, "date": NOW_MS + 60_000}], "SGV outside the completed range", 2),
        ([STORED, {**STORED, "sgv": 99}], "Conflicting SGVs in the completed range", 2),
        ([STORED, STORED, STORED], None, 2),
    ],
    ids=["invalid-reading", "outside-range", "conflicting-identity", "oversize-report"],
)
async def test_bad_completed_report_cannot_establish_coverage(
    hass, entry, monkeypatch, rows, message, cap
):
    monkeypatch.setattr(sgv_history, "_ROW_LIMIT", cap)
    source = UnfilteredSource(*rows)
    history = SGVHistory(hass, entry, source)
    with pytest.raises(NightscoutConnectionError, match="completed SGV range|local row limit") as error:
        await history.async_refresh(NOW)
    if message is not None:
        assert str(error.value.__cause__) == message
    assert (await recent(history))["status"] == "unavailable"

    source.rows = [STORED, STORED.copy()]
    await history.async_refresh(NOW)
    report = await recent(SGVHistory(hass, entry, source))
    assert report["status"] == "complete"
    assert values(report) == [("acknowledged", 123.25)]


@pytest.mark.parametrize(
    ("changes", "checkpoint", "message"),
    [
        ([], NOW_MS - 1, "cursor did not progress"),
        ([], True, "cursor did not progress"),
        ([{"id": "", "modified": NOW_MS + 1, "deleted": True}], NOW_MS + 1, "identity or version"),
        ([{"id": "acknowledged", "modified": NOW_MS + 1}], NOW_MS + 1, "Invalid SGV change reading"),
    ],
    ids=["backwards", "boolean-cursor", "missing-identity", "missing-reading"],
)
async def test_invalid_delta_preserves_restart_checkpoint_and_revision(
    hass, entry, changes, checkpoint, message
):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    before = await recent(history)
    source.changes.append((changes, checkpoint))
    with pytest.raises(NightscoutConnectionError, match=message):
        await history.async_refresh(NOW + SECOND)

    reopened = SGVHistory(hass, entry, source)
    assert await recent(reopened) == before
    assert reopened.revision == history.revision
    valid = {**STORED, "modified": NOW_MS + 2, "sgv": 124.75}
    stale_tombstone = {"id": "acknowledged", "modified": NOW_MS + 1, "deleted": True}
    source.changes.append(([valid, stale_tombstone], NOW_MS + 2))
    await reopened.async_refresh(NOW + SECOND * 2)
    assert source.cursors[-1] == NOW_MS
    assert values(await recent(SGVHistory(hass, entry, source))) == [("acknowledged", 124.75)]
    assert reopened.revision == history.revision + 1


@pytest.mark.parametrize("days", [True, 0, 31])
def test_retention_requires_a_whole_supported_day_count(hass, entry, days):
    with pytest.raises(ValueError, match="Invalid SGV history retention"):
        SGVHistory(hass, entry, Source(), days)


async def test_window_validation_keeps_submillisecond_and_offset_semantics(hass, entry):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    naive = NOW.replace(tzinfo=None)
    with pytest.raises(ValueError, match="must include a timezone"):
        await history.async_refresh(naive)
    for start, end in ((naive, NOW), (NOW, naive), (NOW, NOW)):
        with pytest.raises(ValueError, match="increasing timezone-aware interval"):
            await history.async_range(start, end)

    measured = NOW - SECOND
    start = measured + timedelta(microseconds=10)
    end = measured + timedelta(microseconds=100)
    empty = await history.async_range(start, end, allow_remote=False)
    assert empty["status"] == "complete"
    assert empty["readings"] == []
    assert empty["missing_ranges"] == []
    assert empty["as_of"] is None

    await history.async_refresh(NOW)
    with pytest.raises(ValueError, match="must include a timezone"):
        history.select_current(NOW, naive, 123.25)
    offset = timezone(-HOUR * 5)
    assert history.select_current(NOW.astimezone(offset), None, None) == (measured, 123.25, "Flat")
    result = await history.async_range((measured - SECOND).astimezone(offset), start, allow_remote=False)
    assert values(result) == [("acknowledged", 123.25)]


async def test_mode_change_clears_old_overflow_and_fenceless_reload_is_authoritative(hass, entry):
    away = NOW - DAY - HOUR
    source = Source(STORED, row("old", away, 92.5))
    source.uses_v3 = False
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    assert values(await history.async_range(away, away + SECOND)) == [("old", 92.5)]

    source.uses_v3 = True
    source.fence = None
    source.rows = [STORED]
    await history.async_refresh(NOW + SECOND)
    source.unavailable = True
    assert (await history.async_range(away, away + SECOND))["status"] == "unavailable"

    source.unavailable = False
    source.rows = []
    reopened = SGVHistory(hass, entry, source)
    await reopened.async_refresh(NOW + SECOND * 2)
    assert source.cursors == []
    assert (await recent(reopened))["status"] == "complete"
    assert values(await recent(reopened)) == []


async def test_rewind_and_retention_expansion_replace_the_authoritative_window(hass, entry):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    rewound = NOW - SECOND * 15
    source.rows = []
    await history.async_refresh(rewound)
    assert values(await recent(history)) == []

    older = row("expanded", NOW - DAY - HOUR, 138.125)
    source.rows = [older]
    widened = SGVHistory(hass, entry, source, days=2)
    await widened.async_refresh(rewound)
    reopened = SGVHistory(hass, entry, source, days=2)
    assert values(await reopened.async_range(NOW - 2 * DAY + HOUR, NOW, allow_remote=False)) == [
        ("expanded", 138.125)
    ]


async def test_oversize_combined_update_preserves_acknowledged_storage(hass, entry, monkeypatch):
    monkeypatch.setattr(sgv_history, "_ROW_LIMIT", 1)
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    new = row("additional", NOW, 144.125, NOW_MS + 1)
    source.changes.append(([new], NOW_MS + 1))
    with pytest.raises(NightscoutConnectionError, match="Retained SGV history exceeds"):
        await history.async_refresh(NOW + SECOND)
    reopened = SGVHistory(hass, entry, source)
    assert values(await recent(reopened)) == [("acknowledged", 123.25)]
    assert reopened.revision == history.revision


async def test_oversize_commit_preserves_the_previous_file(hass, entry, monkeypatch):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    path = storage_path(hass, entry)
    before = await hass.async_add_executor_job(path.read_bytes)
    monkeypatch.setattr(sgv_history, "_FILE_LIMIT", len(before))
    source.changes.append(([row("additional", NOW, 175, NOW_MS + 1)], NOW_MS + 1))
    with pytest.raises(NightscoutConnectionError, match="Could not commit") as error:
        await history.async_refresh(NOW + SECOND)
    assert str(error.value.__cause__) == "SGV storage size exceeds its limit"
    assert await hass.async_add_executor_job(path.read_bytes) == before
    assert values(await recent(history)) == [("acknowledged", 123.25)]


async def test_post_replacement_write_error_recovers_the_actual_generation(hass, entry, monkeypatch):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    peer = SGVHistory(hass, entry, source)
    await peer.async_load()
    before = peer.revision
    write = sgv_history.write_utf8_file_atomic

    def replace_then_raise(*args, **kwargs):
        write(*args, **kwargs)
        raise WriteError("synthetic error after replacement")

    source.changes.append(([{**STORED, "modified": NOW_MS + 1, "sgv": 148.5}], NOW_MS + 1))
    with monkeypatch.context() as patch:
        patch.setattr(sgv_history, "write_utf8_file_atomic", replace_then_raise)
        with pytest.raises(NightscoutConnectionError, match="Could not commit"):
            await history.async_refresh(NOW + SECOND)

    for reader in (history, peer, SGVHistory(hass, entry, source)):
        assert values(await recent(reader)) == [("acknowledged", 148.5)]
        assert reader.revision == before + 1


async def test_current_query_distinguishes_an_unavailable_gap_from_an_empty_gap(hass, entry):
    source = Source()
    wide = SGVHistory(hass, entry, source, days=3)
    await wide.async_refresh(NOW)
    assert await wide.async_select_current(NOW, None, None) is None
    narrow = SGVHistory(hass, entry, source)
    await narrow.async_load()

    source.unavailable = True
    with pytest.raises(NightscoutConnectionError, match="synthetic source unavailable"):
        await narrow.async_select_current(NOW, None, None)
    source.unavailable = False
    assert await narrow.async_select_current(NOW, None, None) is None
    completed = await narrow.async_range(NOW - 2 * DAY, NOW)
    assert completed["status"] == "complete"
    assert completed["readings"] == []


async def test_current_query_cannot_select_from_an_incomplete_combined_gap(hass, entry, monkeypatch):
    monkeypatch.setattr(sgv_history, "_ROW_LIMIT", 1)
    old = NOW - 2 * DAY + HOUR
    cached = NOW - DAY - HOUR
    source = Source(row("older", old, 98), row("cached", cached, 103))
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    assert values(await history.async_range(cached, cached + SECOND)) == [("cached", 103)]
    source.rows = [row("older", old, 98)]
    with pytest.raises(NightscoutConnectionError, match="Current Nightscout SGV window is incomplete"):
        await history.async_select_current(NOW, None, None)


async def test_adjacent_overflow_bridges_while_nonadjacent_entries_are_evicted(hass, entry):
    start = NOW - 3 * DAY
    source = Source(*(row(f"older-{index}", start + index * HOUR, 100 + index) for index in range(7)))
    history = SGVHistory(hass, entry, source)
    await history.async_range(start, start + HOUR)
    await history.async_range(start + HOUR, start + HOUR * 2)
    source.unavailable = True
    bridged = await history.async_range(start, start + HOUR * 2)
    assert bridged["status"] == "complete"
    assert values(bridged) == [("older-0", 100), ("older-1", 101)]

    source.unavailable = False
    for index in range(3, 7):
        point = start + HOUR * index
        assert (await history.async_range(point, point + SECOND))["status"] == "complete"
    source.unavailable = True
    assert (await history.async_range(start, start + HOUR * 2))["status"] == "unavailable"
    assert values(await history.async_range(start + HOUR * 6, start + HOUR * 6 + SECOND)) == [
        ("older-6", 106)
    ]


async def test_overflow_and_remote_merges_do_not_exceed_range_cap(hass, entry, monkeypatch):
    monkeypatch.setattr(sgv_history, "_ROW_LIMIT", 1)
    old = NOW - DAY - HOUR
    source = Source(STORED, row("older", old, 96))
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    expected_gap = [{"start": int(old.timestamp() * 1000), "end": NOW_MS - 86_400_000}]
    before_cache = await history.async_range(old, NOW)
    assert before_cache["status"] == "partial"
    assert before_cache["missing_ranges"] == expected_gap
    assert values(before_cache) == [("acknowledged", 123.25)]

    assert values(await history.async_range(old, old + SECOND)) == [("older", 96)]
    source.unavailable = True
    assert await history.async_range(old, NOW) == before_cache


async def test_overflow_is_discarded_when_backfill_exceeds_its_cap(hass, entry, monkeypatch):
    monkeypatch.setattr(sgv_history, "_ROW_LIMIT", 1)
    old = NOW - DAY - HOUR
    source = Source(row("older", old, 90))
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    assert values(await history.async_range(old, old + SECOND)) == [("older", 90)]

    source.changes.append(([row("late", old, 92, NOW_MS + 1)], NOW_MS + 1))
    await history.async_refresh(NOW + SECOND)
    source.unavailable = True
    reply = await history.async_range(old, old + SECOND)
    assert reply["status"] == "unavailable"
    assert reply["readings"] == []


async def test_remove_failure_keeps_storage_and_allows_retry(hass, entry, monkeypatch):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    await history.async_refresh(NOW)
    path = storage_path(hass, entry)
    unlink = Path.unlink

    def blocked(self, missing_ok=False):
        if self == path:
            raise PermissionError("synthetic sharing violation")
        unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", blocked)
        with pytest.raises(NightscoutConnectionError, match="Could not remove"):
            await history.async_remove()
    assert values(await recent(history)) == [("acknowledged", 123.25)]
    await history.async_remove()
    assert not await hass.async_add_executor_job(path.exists)
    assert (await recent(history))["status"] == "unavailable"


@pytest.mark.parametrize("mutation", ["refresh", "remove"])
async def test_cancelled_mutation_finishes_before_a_queued_reader(hass, entry, monkeypatch, mutation):
    source = Source(STORED)
    history = SGVHistory(hass, entry, source)
    path = storage_path(hass, entry)
    if mutation == "remove":
        await history.async_refresh(NOW)

    started = asyncio.Event()
    release = Event()
    write = sgv_history.write_utf8_file_atomic
    unlink = Path.unlink

    def wait_for_release():
        hass.loop.call_soon_threadsafe(started.set)
        if not release.wait(timeout=10):
            raise TimeoutError("test failed to release the native mutation")

    def delayed_write(*args, **kwargs):
        wait_for_release()
        write(*args, **kwargs)

    def delayed_unlink(self, missing_ok=False):
        if self == path:
            wait_for_release()
        unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        if mutation == "refresh":
            patch.setattr(sgv_history, "write_utf8_file_atomic", delayed_write)
            mutator = asyncio.create_task(history.async_refresh(NOW))
        else:
            patch.setattr(Path, "unlink", delayed_unlink)
            mutator = asyncio.create_task(history.async_remove())

        try:
            await asyncio.wait_for(started.wait(), timeout=10)
            mutator.cancel()
            peer = SGVHistory(hass, entry, source)
            reader = asyncio.create_task(recent(peer))
            await asyncio.sleep(0)
            assert not reader.done()
            assert not mutator.done()
        finally:
            release.set()

        with pytest.raises(asyncio.CancelledError):
            await mutator
        result = await reader

    if mutation == "refresh":
        assert result["status"] == "complete"
        assert values(result) == [("acknowledged", 123.25)]
        assert await hass.async_add_executor_job(path.exists)
    else:
        assert result["status"] == "unavailable"
        assert not await hass.async_add_executor_job(path.exists)
