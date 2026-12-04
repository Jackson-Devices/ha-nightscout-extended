"""Nightscout API client and parsing.

Kept free of Home Assistant imports so the parsing can be tested on its own.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import time
from typing import Any, Literal
from urllib.parse import quote

import aiohttp
from yarl import URL

from .treatment_time import treatment_end, treatment_start

_LOGGER = logging.getLogger(__name__)

ApiVersion = Literal["auto", "v1", "v2", "v3"]
API_VERSIONS = ("auto", "v1", "v2", "v3")

PROPERTIES = "bgnow,delta,direction,iob,cob,ar2,basal"
_V1_TREATMENTS = "/api/v1/treatments.json"
_TREATMENT_LIMIT = 1000
_CALENDAR_PAGE_SIZE = 1000
_CALENDAR_MAX_PAGES = 10
_AGE_LEGACY_COUNTS = (100, 1000, 10000)
_V1_DEVICESTATUS = "/api/v1/devicestatus/"
_V3_DEVICESTATUS = "/api/v3/devicestatus"
_RESERVOIR_MAX_AGE = timedelta(hours=1)
_RESERVOIR_UPLOAD_SKEW = timedelta(minutes=1)
_LEGACY_RESERVOIR_LIMIT = 1000
_V3_VERSION = "/api/v3/version"
_V3_ENTRIES = "/api/v3/entries"
_V3_TREATMENTS = "/api/v3/treatments"
_V3_PAGE_SIZE = 100
_V3_MAX_PAGES = 100
_V3_SGV_CLOCK_SKEW = timedelta(seconds=60)
_CURRENT_SGV_MAX_AGE = timedelta(days=2)


class NightscoutAuthError(Exception):
    """The URL answered but rejected the credentials."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NightscoutConnectionError(Exception):
    """Nightscout could not be reached or answered with something unexpected."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NightscoutStatusError(NightscoutConnectionError):
    """Nightscout replied with a JSON value that has no status settings."""


class NightscoutResponseError(NightscoutConnectionError):
    """Nightscout did not send valid JSON."""


class CalendarReadError(NightscoutConnectionError):
    """A calendar read could not establish a complete result."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _V3PageLimitError(NightscoutConnectionError):
    """The requested v3 page size exceeds the configured server maximum."""


@dataclass(frozen=True)
class _Bearer:
    token: str = field(repr=False)
    expires: float


@dataclass
class ForecastPoint:
    time: datetime
    mgdl: float


@dataclass
class Treatment:
    """A Nightscout treatment: a meal, a dose, a note, or anything else Care Portal can log."""

    uid: str
    time: datetime
    event_type: str
    carbs: float | None = None
    insulin: float | None = None
    notes: str | None = None
    entered_by: str | None = None
    duration_min: float | None = None
    end_time: datetime | None = None

    @property
    def summary(self) -> str:
        parts = []
        if self.carbs:
            parts.append(f"{self.carbs:g} g carbs")
        if self.insulin:
            parts.append(f"{self.insulin:g} U insulin")
        if parts:
            return f"{self.event_type}: {', '.join(parts)}"
        if self.notes:
            return self.notes.strip().splitlines()[0][:120]
        return self.event_type


@dataclass(frozen=True)
class ReservoirReading:
    """An AAPS reservoir reading with its pump-contact time and exact uploader label."""

    units: int | float
    source_time: datetime
    uploader: str = field(repr=False)


@dataclass(frozen=True)
class AgeMarker:
    """Source occurrence time and event type for a treatment age."""

    time: datetime
    event_type: str


@dataclass
class NightscoutData:
    """One poll's worth of values. Glucose values are always mg/dL here."""

    glucose: float | None = None
    glucose_time: datetime | None = None
    delta: float | None = None
    direction: str | None = None
    iob: float | None = None
    iob_source: str | None = None
    cob: float | None = None
    cob_source: str | None = None
    basal: float | None = None
    forecast: list[ForecastPoint] = field(default_factory=list)
    treatments: list[Treatment] = field(default_factory=list)  # sorted by time, past and future
    age_markers: dict[str, AgeMarker] | None = None
    reservoir: ReservoirReading | None = None
    alarm_glucose: float | None = None
    alarm_glucose_time: datetime | None = None
    forecast_source_time: datetime | None = None
    # Nightscout's current-reading display shows the newest raw entry, error codes included.
    cgm_error_code: int | None = None
    # Nightscout's own change inputs (lib/plugins/bgnow.js calcDelta), for the card's change text.
    delta_display: str | None = None
    delta_recent_mean: float | None = None
    delta_previous_mean: float | None = None
    treatment_issues: dict[str, int | dict[str, int]] = field(default_factory=dict)

    def last_treatment(self, attr: str, now: datetime) -> Treatment | None:
        """The most recent treatment at or before `now` with a non-zero `attr` (carbs or insulin)."""
        for t in reversed(self.treatments):
            if t.time <= now and getattr(t, attr):
                return t
        return None

    def forecast_at(self, minutes: int) -> ForecastPoint | None:
        """The forecast point closest to `minutes` after the AR2 source (within 3 min)."""
        if not self.forecast or self.forecast_source_time is None:
            return None
        target = self.forecast_source_time.timestamp() + minutes * 60
        best = min(self.forecast, key=lambda p: abs(p.time.timestamp() - target))
        return best if abs(best.time.timestamp() - target) <= 180 else None


def _ms_to_dt(ms: Any) -> datetime | None:
    value = _num(ms)
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _latest_raw_sample(
    bgnow: dict[str, Any], now: datetime,
) -> tuple[dict[str, Any] | None, datetime | None]:
    # Stock bgnow.last omits error values; the raw bucket is visited newest first.
    rows = bgnow.get("sgvs")
    if not isinstance(rows, list):
        return None, None
    latest = None
    latest_time = None
    for row in rows:
        if not isinstance(row, dict) or isinstance(row.get("mills"), bool):
            return None, None
        when = _ms_to_dt(row.get("mills"))
        if when is None:
            return None, None
        if when <= now and (latest_time is None or when > latest_time):
            latest = row
            latest_time = when
    return latest, latest_time


def parse_properties(
    props: dict[str, Any], *, now: datetime | None = None,
) -> NightscoutData:
    """Turn a /api/v2/properties response into NightscoutData.

    Every plugin is optional: a Nightscout without `cob` enabled simply leaves cob as None.
    """
    data = NightscoutData()

    bgnow = _object(props.get("bgnow"))
    data.glucose = _num(bgnow.get("last"))
    data.glucose_time = _ms_to_dt(bgnow.get("mills"))
    # Nightscout AR2 starts from bgnow.mills, even if the raw reading is newer.
    data.forecast_source_time = data.glucose_time
    raw, raw_time = _latest_raw_sample(
        bgnow, now if now is not None else datetime.now(timezone.utc),
    )

    delta = _object(props.get("delta"))
    data.delta = _num(delta.get("mgdl"))
    display = delta.get("display")
    data.delta_display = display if isinstance(display, str) and display else None
    data.delta_recent_mean = _num(bgnow.get("mean"))
    data.delta_previous_mean = _num(delta.get("mean5MinsAgo"))

    direction = _object(props.get("direction"))
    data.direction = direction.get("value") or None
    if raw is not None and raw_time is not None:
        data.alarm_glucose = _num(raw.get("mgdl"))
        data.alarm_glucose_time = raw_time
        # Nightscout's display shows the newest raw entry (lib/client/index.js updateCurrentSGV): 39 as a
        # number (owner decision E-1d) and codes below 39 as CGM error codes, which are not glucose values.
        raw_mgdl = data.alarm_glucose
        if (raw_mgdl is not None and raw_mgdl <= 39
                and (data.glucose_time is None or raw_time >= data.glucose_time)):
            if raw_mgdl == 39:
                data.glucose = raw_mgdl
            else:
                data.glucose = None
                data.cgm_error_code = int(raw_mgdl) if float(raw_mgdl).is_integer() else None
            data.glucose_time = raw_time
            data.delta = None  # Stock bgnow delta uses glucose values strictly above 39.
            data.delta_display = data.delta_recent_mean = data.delta_previous_mean = None
            raw_direction = raw.get("direction")
            data.direction = raw_direction if isinstance(raw_direction, str) and raw_direction else None

    iob = _object(props.get("iob"))
    data.iob = _num(iob.get("iob"))
    data.iob_source = iob.get("source")

    cob = _object(props.get("cob"))
    data.cob = _num(cob.get("cob"))
    data.cob_source = cob.get("source")

    basal = _object(_object(props.get("basal")).get("current"))
    data.basal = _num(basal.get("totalbasal"))

    predicted = _object(_object(props.get("ar2")).get("forecast")).get("predicted")
    for point in predicted if isinstance(predicted, list) else ():
        if not isinstance(point, dict):
            continue
        when, mgdl = _ms_to_dt(point.get("mills")), _num(point.get("mgdl"))
        if when is not None and mgdl is not None:
            data.forecast.append(ForecastPoint(when, mgdl))
    data.forecast.sort(key=lambda p: p.time)
    if data.forecast and data.forecast_source_time is None:
        # Stock AR2 falls back to its sandbox clock without bgnow.mills.
        data.forecast_source_time = data.forecast[0].time - timedelta(minutes=5, seconds=2)
    return data


_JS_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_JS_RADIX = {"x": (16, r"[0-9a-fA-F]+"), "b": (2, r"[01]+"), "o": (8, r"[0-7]+")}


def _js_array_string(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(_js_array_string(item) for item in value)
    if isinstance(value, dict):
        return "[object Object]"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def js_number(value: Any) -> float | None:
    """Convert a JSON value as JavaScript Number does, omitting non-finite results."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, list):
        value = _js_array_string(value)
    if isinstance(value, str):
        value = value.strip().strip("\ufeff").strip()
        if not value:
            return 0.0
        if value.startswith(("0x", "0X", "0b", "0B", "0o", "0O")):
            radix, digits = _JS_RADIX[value[1].lower()]
            if not re.fullmatch(digits, value[2:]):
                return None
            try:
                value = int(value[2:], radix)
            except ValueError:
                return None
        elif not _JS_DECIMAL.fullmatch(value):
            return None
    return _num(value)


def _js_truthy(value: Any) -> bool:
    if type(value) is float and math.isnan(value):
        return False
    return value is not None and value is not False and not (
        type(value) in (int, float, str) and not value
    )


def raw_sgv_value(row: dict[str, Any]) -> float | None:
    """Classify entries as stock does, checking MBG before SGV."""
    value = row.get("sgv")
    if _js_truthy(row.get("mbg")) or not _js_truthy(value):
        return None
    return js_number(value)


def _wire_treatment_amount(value: Any) -> float | None:
    """Stock v1 has already applied Number() and sends nonfinite quantities as null."""
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if value and math.isfinite(value) else None
    except OverflowError:
        return None


_TreatmentIssue = Callable[[str, str, str], None]


def _make_treatment(
    item: dict[str, Any], uid: str | None, when: datetime, *, raw_amounts: bool = False,
    on_issue: _TreatmentIssue | None = None,
) -> Treatment:
    duration, end, invalid = treatment_end(item, when)
    if raw_amounts and "durationInMilliseconds" in item:
        duration_ms = js_number(item["durationInMilliseconds"])
        duration = None if duration_ms is None else duration_ms / 60_000
    convert_amount = js_number if raw_amounts else _wire_treatment_amount
    amounts: dict[str, float | None] = {}
    for name in ("carbs", "insulin"):
        value = item.get(name)
        amount = convert_amount(value) if value is not None else None
        amounts[name] = amount
        if amount is None and value is not None and (type(value) not in (int, float) or value != 0):
            invalid.append(name)

    identity = uid or str(item.get("_id") or item.get("identifier") or f"{item.get('eventType')}-{when.isoformat()}")
    if on_issue is not None:
        for name in invalid:
            on_issue("treatment_quantity_invalid", name, identity)
    notes = item.get("notes")
    return Treatment(
        uid=identity,
        time=when,
        event_type=str(item.get("eventType") or "Treatment"),
        carbs=amounts["carbs"],
        insulin=amounts["insulin"],
        notes=notes if isinstance(notes, str) and notes.strip() else None,
        entered_by=_text(item.get("enteredBy")),
        duration_min=duration,
        end_time=end,
    )


def parse_treatments(items: Any, *, on_issue: _TreatmentIssue | None = None) -> list[Treatment]:
    """Turn the stock v1 treatment response into treatments, oldest first."""
    if not isinstance(items, list):
        return []
    rows = []
    for index, item in enumerate(items):
        if isinstance(item, dict):
            rows.append(item)
        elif on_issue is not None:
            on_issue("treatment_time_invalid", "row", str(index))
    return _project_treatments(rows, on_issue=on_issue)


def _v3_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return None


def _v3_result(payload: Any, path: str, kind: type) -> Any:
    if isinstance(payload, dict) and payload.get("status") == 200 and isinstance(payload.get("result"), kind):
        return payload["result"]
    raise NightscoutConnectionError(f"Unexpected v3 response from {path}")


def _source_id(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _reservoir_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or value[10:11] != "T":
        return None
    try:
        contact = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return contact.astimezone(timezone.utc) if contact.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _reservoir_upload_in_window(
    row: dict[str, Any], field: str, earliest: datetime, latest: datetime,
) -> bool:
    raw = row.get(field)
    uploaded = _ms_to_dt(raw) if field == "date" else _reservoir_timestamp(raw)
    return uploaded is not None and earliest <= uploaded <= latest


def select_reservoir(
    rows: list[dict[str, Any]], now: datetime, uploader: str | None,
) -> ReservoirReading | None:
    """Find the newest qualifying AAPS pump contact from one exact uploader."""
    earliest = now - _RESERVOIR_MAX_AGE
    discovered: set[str | None] = set()
    observations: dict[str, list[tuple[datetime, int | float | None]]] = {}
    for row in rows:
        device = _source_id(row.get("device"))
        if row.get("isValid") is False or (uploader is not None and device != uploader):
            continue
        pump = _object(row.get("pump"))
        status = _object(pump.get("status"))
        if "reservoir" not in pump and "timestamp" not in status:
            continue
        discovered.add(device)
        contact = _reservoir_timestamp(status.get("timestamp"))
        if device is None or contact is None or not earliest <= contact <= now:
            continue
        raw = pump.get("reservoir")
        amount = raw if type(raw) is int or (type(raw) is float and math.isfinite(raw)) else None
        observations.setdefault(device, []).append((contact, amount if amount is not None and amount >= 0 else None))

    if uploader is None and len(discovered) == 1:
        uploader = next(iter(discovered))
    if uploader is None or not (candidates := observations.get(uploader)):
        return None
    latest = max(contact for contact, _ in candidates)
    amounts = {amount for contact, amount in candidates if contact == latest}
    if len(amounts) != 1 or (amount := amounts.pop()) is None:
        return None
    return ReservoirReading(amount, latest, uploader)


def _treatment_identity(row: dict[str, Any]) -> tuple[str, str] | None:
    storage_id = _source_id(row.get("_id"))
    if storage_id is not None:
        return "_id", storage_id
    identifier = _source_id(row.get("identifier"))
    return ("identifier", identifier) if identifier is not None else None


def _current_treatment_rows(
    rows: list[dict[str, Any]],
) -> list[tuple[str | None, dict[str, Any]]]:
    # Preserve the Mongo _id when an observed identifier alias names the same row.
    aliases: dict[str, str | None] = {}
    for row in rows:
        identifier = _source_id(row.get("identifier"))
        storage_id = _source_id(row.get("_id"))
        if identifier is not None and storage_id is not None:
            if aliases.setdefault(identifier, storage_id) != storage_id:
                aliases[identifier] = None  # conflicting pairs cannot identify another row

    chosen: dict[tuple[str, str | int], tuple[tuple[float, bool], str | None, dict[str, Any]]] = {}
    for index, row in enumerate(rows):
        identity = _treatment_identity(row)
        if identity is not None and identity[0] == "identifier":
            storage_id = aliases.get(identity[1])
            if storage_id is not None:
                identity = ("_id", storage_id)
        # An anonymous row is its own occurrence, including at a shared time.
        key = identity if identity is not None else ("row", index)
        uid = identity[1] if identity is not None else None
        modified = _num(row.get("srvModified"))
        deleted = row.get("isValid") is False
        rank = (modified if modified is not None else -math.inf, deleted)
        if key not in chosen or rank > chosen[key][0]:
            chosen[key] = (rank, uid, row)

    return [(uid, row) for (_, deleted), uid, row in chosen.values() if not deleted]


def _v3_treatment_start(row: dict[str, Any]) -> datetime | None:
    if "mills" in row:
        return treatment_start(row)
    # The v3 date is its occurrence clock. Mixed-origin rows may only have created_at or sysTime.
    return treatment_start({"mills": row.get("date")}) or treatment_start(row)


def _project_treatments(
    rows: list[dict[str, Any]], *, start: datetime | None = None, end: datetime | None = None,
    raw_amounts: bool = False, on_issue: _TreatmentIssue | None = None,
) -> list[Treatment]:
    treatments = []
    read_start = _v3_treatment_start if raw_amounts else treatment_start
    for index, (uid, row) in enumerate(_current_treatment_rows(rows)):
        when = read_start(row)
        if when is None:
            if on_issue is not None:
                on_issue("treatment_time_invalid", "time", uid or str(index))
            continue
        if (start is None or start <= when) and (end is None or when < end):
            treatments.append(_make_treatment(row, uid, when, raw_amounts=raw_amounts, on_issue=on_issue))
    treatments.sort(key=lambda treatment: treatment.time)
    return treatments


def _merge_v3_treatments(
    rows: list[dict[str, Any]], start: datetime, end: datetime, *, on_issue: _TreatmentIssue | None = None,
) -> list[Treatment]:
    return _project_treatments(rows, start=start, end=end, raw_amounts=True, on_issue=on_issue)


_DIRECTIONS = {
    name.casefold(): name
    for name in (
        "TripleUp", "DoubleUp", "SingleUp", "FortyFiveUp", "Flat", "FortyFiveDown",
        "SingleDown", "DoubleDown", "TripleDown", "NONE", "NOT COMPUTABLE", "RATE OUT OF RANGE",
    )
}


def _apply_v3_glucose(
    data: NightscoutData, sample: tuple[datetime, float, str | None] | None,
) -> None:
    if sample is None:
        data.glucose = data.glucose_time = data.direction = data.cgm_error_code = None
        data.alarm_glucose = data.alarm_glucose_time = None
        data.delta = data.delta_display = data.delta_recent_mean = data.delta_previous_mean = None
        return

    when, glucose, direction = sample
    if (data.glucose_time, data.glucose) != (when, glucose):
        data.delta = data.delta_display = data.delta_recent_mean = data.delta_previous_mean = None
        data.direction = _DIRECTIONS.get(direction.casefold(), direction) if direction else None
    data.alarm_glucose, data.alarm_glucose_time = glucose, when
    data.glucose_time = when
    data.glucose = glucose if glucose >= 39 else None
    data.cgm_error_code = int(glucose) if glucose < 39 and glucose.is_integer() else None


class NightscoutClient:
    """Read legacy data or a mix of v3 collections and calculated v2 properties."""

    def __init__(
        self, session: aiohttp.ClientSession, url: str, credential: str | None,
        *, api_version: ApiVersion = "auto",
    ) -> None:
        if api_version not in API_VERSIONS:
            raise ValueError("Unsupported Nightscout read API")
        self._api_version = api_version
        self._session = session
        self.url = url.rstrip("/")
        self._credential = (credential or "").strip() or None
        self._use_secret = False
        self._use_v3 = False
        self._bearer: _Bearer | None = None
        self._bearer_lock = asyncio.Lock()
        self._treatment_warnings: set[tuple[str, str, str]] = set()

    async def _request(
        self, path: str, query: dict[str, str] | None = None,
        *, headers: dict[str, str] | None = None, endpoint: str | None = None,
    ) -> Any:
        # Use static endpoint labels. Exceptions, redirect locations, and error bodies
        # can echo auth headers, the legacy query token, or the exchange path.
        label = endpoint or path
        try:
            async with self._session.get(
                URL(f"{self.url}{path}", encoded=True),
                headers={"Accept": "application/json", **(headers or {})},
                params=query, timeout=aiohttp.ClientTimeout(total=20), allow_redirects=False,
            ) as resp:
                if resp.status in (401, 403):
                    raise NightscoutAuthError(f"HTTP {resp.status} from {label}", status=resp.status)
                if 300 <= resp.status < 400:
                    raise NightscoutConnectionError(f"{label} redirected (HTTP {resp.status})")
                if resp.status != 200:
                    if resp.status == 400 and path in (_V3_ENTRIES, _V3_TREATMENTS):
                        try:
                            body = await resp.json(content_type=None)
                        except ValueError:
                            body = None
                        if isinstance(body, dict) and body.get("message") == "Parameter limit out of tolerance":
                            raise _V3PageLimitError(f"HTTP 400 from {label}: page limit rejected", status=400)
                    raise NightscoutConnectionError(f"HTTP {resp.status} from {label}", status=resp.status)
                try:
                    return await resp.json(content_type=None)
                except ValueError:
                    raise NightscoutResponseError(f"Not JSON from {label}") from None
        except (aiohttp.ClientError, TimeoutError, ValueError):
            raise NightscoutConnectionError(f"Request failed for {label}") from None

    async def _get(
        self, path: str, query: dict[str, str] | None = None, *, use_secret: bool | None = None,
    ) -> Any:
        params = dict(query or {})
        headers = {}
        if self._credential:
            use_secret = self._use_secret if use_secret is None else use_secret
            if use_secret:
                headers["api-secret"] = hashlib.sha1(self._credential.encode()).hexdigest()
            else:
                params["token"] = self._credential
        return await self._request(path, params, headers=headers)

    async def _legacy_status(self, use_secret: bool) -> dict[str, Any]:
        status = await self._get("/api/v1/status.json", use_secret=use_secret)
        if not isinstance(status, dict) or not isinstance(status.get("settings"), dict):
            raise NightscoutStatusError("Unexpected /api/v1/status.json response")
        # Some installations serve status without authentication.
        await self._get("/api/v2/properties/bgnow", use_secret=use_secret)
        return status

    async def async_get_status(self) -> dict[str, Any]:
        """Check site metadata and establish the read mode for subsequent requests."""
        try:
            status = await self._legacy_status(self._use_secret)
        except NightscoutAuthError as raw_error:
            if not self._credential or self._use_secret or self._use_v3:
                raise
            try:
                status = await self._legacy_status(True)
            except NightscoutAuthError:
                raise raw_error from None
            self._use_secret = True
        if self._api_version == "v3" and (not self._credential or self._use_secret):
            raise NightscoutAuthError("Nightscout v3 requires a readable subject token")
        if (
            self._api_version in ("auto", "v3") and self._credential
            and not self._use_secret and not self._use_v3
        ):
            await self._select_v3()
        return status

    async def _select_v3(self) -> None:
        try:
            version = _v3_result(await self._request(_V3_VERSION), _V3_VERSION, dict)
        except NightscoutConnectionError as err:
            if self._api_version == "auto" and err.status in (404, 405):
                return
            raise
        api_version = version.get("apiVersion")
        if not isinstance(api_version, str) or not api_version.startswith("3."):
            raise NightscoutConnectionError(f"Unexpected API version from {_V3_VERSION}")
        try:
            bearer = await self._exchange_bearer()
        except NightscoutConnectionError as err:
            if self._api_version == "auto" and err.status in (404, 405):
                return
            raise
        except NightscoutAuthError as err:
            # Old deployments can allow the raw token on the two proved legacy routes
            # without accepting it as a subject at the exchange endpoint.
            if self._api_version == "auto" and err.status == 401:
                return
            raise
        self._bearer = bearer
        self._use_v3 = True

    async def _exchange_bearer(self) -> _Bearer:
        label = "Nightscout authorization exchange"
        subject = quote(self._credential or "", safe="")
        payload = await self._request(f"/api/v2/authorization/request/{subject}", endpoint=label)
        if isinstance(payload, dict):
            token = payload.get("token")
            issued, expires = payload.get("iat"), payload.get("exp")
            if (
                isinstance(token, str) and token and not any(char.isspace() for char in token)
                and type(issued) in (int, float) and type(expires) in (int, float)
                and _num(issued) is not None and _num(expires) is not None and issued < expires
            ):
                return _Bearer(token, expires)
        raise NightscoutConnectionError(f"Unexpected response from {label}")

    async def _get_bearer(self, rejected: _Bearer | None = None) -> _Bearer:
        async with self._bearer_lock:
            current = self._bearer
            if current is not None and current is not rejected and current.expires > time():
                return current
            current = await self._exchange_bearer()
            if current.expires <= time():
                raise NightscoutConnectionError("Nightscout authorization exchange returned an expired token")
            self._bearer = current
            return current

    async def _protected_v3(self, path: str, query: dict[str, str]) -> Any:
        bearer = await self._get_bearer()
        try:
            return await self._request(path, query, headers={"Authorization": f"Bearer {bearer.token}"})
        except NightscoutAuthError as err:
            if err.status != 401:
                raise
        bearer = await self._get_bearer(bearer)
        try:
            return await self._request(path, query, headers={"Authorization": f"Bearer {bearer.token}"})
        except NightscoutAuthError as err:
            if err.status == 401 and self._bearer is bearer:
                self._bearer = None
            raise

    async def _v3_pages(self, path: str, query: dict[str, str], limit: int) -> AsyncIterator[list[dict[str, Any]]]:
        if limit <= 0:
            raise NightscoutConnectionError(f"Invalid page limit for {path}")
        size = min(limit, _V3_PAGE_SIZE)
        skip = 0
        for page_number in range(_V3_MAX_PAGES + 1):
            if page_number == _V3_MAX_PAGES:
                # A one-row probe distinguishes an exact full limit from overflow.
                size = 1
            while True:
                try:
                    payload = await self._protected_v3(path, {**query, "limit": str(size), "skip": str(skip)})
                except _V3PageLimitError:
                    if skip or size == 1:
                        raise
                    size = max(1, size // 2)
                else:
                    break
            page = _v3_result(payload, path, list)
            if len(page) > size or any(not isinstance(row, dict) for row in page):
                raise NightscoutConnectionError(f"Invalid collection page from {path}")
            if page_number == _V3_MAX_PAGES:
                if page:
                    raise NightscoutConnectionError(f"Collection paging bound exceeded for {path}")
                return
            yield page
            if len(page) < size:
                return
            skip += size

    async def _v3_glucose(
        self, now: datetime, bgnow_time: datetime | None, bgnow_glucose: float | None,
    ) -> tuple[datetime, float, str | None] | None:
        # Nightscout has already checked bgnow against its own clock. Allow HA's
        # clock to trail it slightly, and corroborate the exact reading below.
        future_bgnow = None
        if (
            bgnow_time is not None and bgnow_glucose is not None
            and timedelta(0) < bgnow_time - now < _V3_SGV_CLOCK_SKEW
        ):
            future_bgnow = bgnow_time
        query = {"date$lte": _v3_iso(future_bgnow or now), "sort$desc": "date"}
        earliest = now - _CURRENT_SGV_MAX_AGE
        async for page in self._v3_pages(_V3_ENTRIES, query, _V3_PAGE_SIZE):
            candidates = []
            crossed_cutoff = False
            for row in page:
                if row.get("isValid") is False:
                    continue
                when = _ms_to_dt(row.get("date"))
                if when is not None and when < earliest:
                    crossed_cutoff = True
                    continue
                value = raw_sgv_value(row)
                if when is None or value is None:
                    continue
                if when > now and (when != future_bgnow or value != bgnow_glucose):
                    continue
                candidates.append((when, value, _text(row.get("direction"))))
            if candidates:
                return max(candidates, key=lambda sample: sample[0])
            if crossed_cutoff:
                return None
        return None

    async def _v3_treatments(
        self, start: datetime, end: datetime, limit: int, *, include_end_ms: bool = False,
        calendar_range: bool = False, on_issue: _TreatmentIssue | None = None,
    ) -> list[Treatment]:
        # The server filters stored values before reading/normalizing them. Older
        # documents can have created_at and no v3 date in storage.
        if start >= end:
            return []
        rows: list[dict[str, Any]] = []
        end_predicate = "lte" if include_end_ms else "lt"
        wire_end = _v3_iso(end)
        upper = end.replace(microsecond=end.microsecond // 1000 * 1000)
        fields = ("created_at",) if calendar_range else ("date", "created_at")
        for key in fields:
            # 15.0.6 assigns each Mongo filter[field] once per predicate.
            # Supply one bound and stop at the local lower bound in store order.
            query = {f"{key}${end_predicate}": wire_end, "sort$desc": key}
            # Use the whole start second for legacy created_at strings that omit
            # fractional digits. The effective timestamp is filtered exactly below.
            lower = start if key == "date" else _v3_iso(start)[:19]
            previous = None
            seen = set()
            async for page in self._v3_pages(_V3_TREATMENTS, query, limit):
                ids = {_treatment_identity(row) for row in page}
                if None in ids:
                    raise NightscoutConnectionError(f"Missing source identity in {_V3_TREATMENTS}")
                if page and not ids.difference(seen):
                    raise NightscoutConnectionError(f"Non-progressing collection page from {_V3_TREATMENTS}")
                seen.update(ids)
                for row in page:
                    raw = row.get(key)
                    when = _ms_to_dt(raw) if key == "date" else _parse_iso(raw)
                    order = when if key == "date" else raw
                    if when is None or (previous is not None and order > previous):
                        raise NightscoutConnectionError(f"Unordered {key} page from {_V3_TREATMENTS}")
                    previous = order
                    if order < lower or (calendar_range and when < start):
                        continue
                    if when < upper or (include_end_ms and when == upper):
                        rows.append(row)
                if previous is not None and previous < lower:
                    break
        if calendar_range:
            # Storage membership was checked above. The calendar applies overlap to the occurrence.
            return _project_treatments(rows, raw_amounts=True, on_issue=on_issue)
        return _merge_v3_treatments(rows, start, end, on_issue=on_issue)

    async def async_get_reservoir(self, now: datetime, uploader: str | None) -> ReservoirReading | None:
        """Read the AAPS upload window, then rank exclusively on pump contact time."""
        # AAPS timestamps the upload after pump contact on the same clock.
        # Allow one minute of upload clock skew without widening contact freshness.
        earliest = now - _RESERVOIR_MAX_AGE
        latest = now + _RESERVOIR_UPLOAD_SKEW
        start, end = _v3_iso(earliest), _v3_iso(latest)
        if self._use_v3:
            rows = []
            for field in ("date", "created_at"):
                seen: set[str] = set()
                # Nightscout 15.0.6 overwrites repeated predicates for a field.
                # Keep the lower bound on the server and enforce both bounds locally.
                query = {
                    f"{field}$gte": start,
                    "sort$desc": field,
                    # The projector on that release only keeps literal top-level names.
                    "fields": "identifier,device,pump,isValid,date,created_at",
                }
                async for page in self._v3_pages(_V3_DEVICESTATUS, query, _V3_PAGE_SIZE):
                    ids = {_source_id(row.get("identifier")) for row in page}
                    if None in ids or (page and not ids.difference(seen)):
                        raise NightscoutConnectionError("Non-progressing v3 device-status range")
                    seen.update(identifier for identifier in ids if identifier is not None)
                    rows.extend(row for row in page if _reservoir_upload_in_window(row, field, earliest, latest))
        else:
            rows = await self._get(
                _V1_DEVICESTATUS,
                {
                    "find[created_at][$gte]": start,
                    "find[created_at][$lte]": end,
                    "count": str(_LEGACY_RESERVOIR_LIMIT),
                },
            )
            if (
                not isinstance(rows, list) or len(rows) >= _LEGACY_RESERVOIR_LIMIT
                or any(not isinstance(row, dict) for row in rows)
            ):
                raise NightscoutConnectionError("Incomplete legacy device-status range")
            rows = [row for row in rows if _reservoir_upload_in_window(row, "created_at", earliest, latest)]
        return select_reservoir(rows, now, uploader)

    async def _async_get_treatment_rows(self, start: datetime, end: datetime, limit: int) -> Any:
        return await self._get(
            _V1_TREATMENTS,
            {"find[created_at][$gte]": _v3_iso(start), "find[created_at][$lte]": _v3_iso(end), "count": str(limit)},
        )

    async def async_get_treatments(
        self, start: datetime, end: datetime, limit: int = _TREATMENT_LIMIT,
        *, issues: dict[str, int | dict[str, int]] | None = None,
    ) -> list[Treatment]:
        report, finish = self._treatment_issue_collector(issues) if issues is not None else (None, None)
        if self._use_v3:
            treatments = await self._v3_treatments(start, end, limit, on_issue=report)
        else:
            rows = await self._async_get_treatment_rows(start, end, limit)
            if not isinstance(rows, list):
                raise NightscoutConnectionError("treatment_response_invalid")
            treatments = parse_treatments(rows, on_issue=report)
        if finish is not None:
            finish()
        return treatments

    async def async_get_calendar_treatments(self, start: datetime, end: datetime) -> list[Treatment]:
        """Read a bounded calendar range through the selected treatment collection."""
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if start >= end:
            return []
        earliest = datetime.min.replace(tzinfo=timezone.utc)
        lower = start - min(start - earliest, timedelta(hours=12))
        def reject_invalid_time(reason: str, _field: str, _uid: str) -> None:
            if reason == "treatment_time_invalid":
                raise CalendarReadError("calendar_response_invalid")

        if self._use_v3:
            try:
                return await self._v3_treatments(
                    lower, end, _TREATMENT_LIMIT, include_end_ms=True,
                    calendar_range=True, on_issue=reject_invalid_time,
                )
            except CalendarReadError:
                raise
            except NightscoutResponseError:
                raise CalendarReadError("calendar_response_invalid") from None
            except (NightscoutAuthError, NightscoutConnectionError):
                raise CalendarReadError("calendar_read_failed") from None

        cursor = end
        records: dict[str, dict[str, Any]] = {}
        boundary_ids: set[str] = set()
        lower_ms = _v3_iso(lower)
        for _ in range(_CALENDAR_MAX_PAGES):
            try:
                page = await self._async_get_treatment_rows(lower, cursor, _CALENDAR_PAGE_SIZE)
            except NightscoutResponseError:
                raise CalendarReadError("calendar_response_invalid") from None
            except (NightscoutAuthError, NightscoutConnectionError):
                raise CalendarReadError("calendar_read_failed") from None
            if not isinstance(page, list) or len(page) > _CALENDAR_PAGE_SIZE:
                raise CalendarReadError("calendar_response_invalid")

            stamps: list[datetime] = []
            page_ids: set[str] = set()
            current_boundary: set[str] = set()
            cursor_ms = _v3_iso(cursor)
            for row in page:
                if not isinstance(row, dict):
                    raise CalendarReadError("calendar_response_invalid")
                uid = row.get("_id")
                created = treatment_start({"created_at": row.get("created_at")})
                stamp = _v3_iso(created) if created is not None else ""
                if (
                    not isinstance(uid, str) or not uid or uid in page_ids or created is None
                    or not lower_ms <= stamp <= cursor_ms
                    or (stamps and stamps[-1] < created)
                    or (uid in records and uid not in boundary_ids)
                ):
                    raise CalendarReadError("calendar_response_invalid")
                stamps.append(created)
                page_ids.add(uid)
                if stamp == cursor_ms:
                    current_boundary.add(uid)
                records[uid] = row

            full = len(page) == _CALENDAR_PAGE_SIZE
            if full and stamps[0] == stamps[-1]:
                # A full tie cannot prove completeness without a secondary server cursor.
                raise CalendarReadError("calendar_cursor_stalled")
            if not boundary_ids.issubset(current_boundary):
                raise CalendarReadError("calendar_response_invalid")
            if not full:
                return parse_treatments(list(records.values()), on_issue=reject_invalid_time)
            # Re-read the oldest millisecond inclusively. If the next page reaches
            # older rows, every equal-time ID has been returned at least once.
            cursor = stamps[-1]
            boundary_ids = {
                row["_id"] for row, created in zip(page, stamps, strict=True) if created == cursor
            }
        raise CalendarReadError("calendar_range_truncated")

    def _treatment_issue_collector(
        self, issues: dict[str, int | dict[str, int]],
    ) -> tuple[_TreatmentIssue, Callable[[], None]]:
        seen: set[tuple[str, str, str]] = set()
        quantities: Counter[str] = Counter()
        invalid_times = 0

        def note(reason: str, name: str, uid: str) -> None:
            nonlocal invalid_times
            key = reason, name, uid
            if key not in self._treatment_warnings and key not in seen:
                # Report the field and stable correlation, never uploader-supplied free text.
                reference = hashlib.sha256(uid.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
                _LOGGER.warning("Nightscout %s (%s, treatment %s)", reason, name, reference)
            seen.add(key)
            if reason == "treatment_time_invalid":
                invalid_times += 1
            else:
                quantities[name] += 1

        def finish() -> None:
            self._treatment_warnings = seen
            if invalid_times:
                issues["treatment_time_invalid"] = invalid_times
            if quantities:
                issues["treatment_quantity_invalid"] = dict(quantities)

        return note, finish

    def _parse_treatment_poll(self, items: Any, data: NightscoutData) -> list[Treatment]:
        if not isinstance(items, list):
            raise NightscoutConnectionError("treatment_response_invalid")
        report, finish = self._treatment_issue_collector(data.treatment_issues)
        treatments = parse_treatments(items, on_issue=report)
        finish()
        return treatments

    async def _legacy_age_rows(
        self, event_types: tuple[str, ...], now: datetime,
    ) -> list[dict[str, Any]]:
        query = {
            f"find[eventType][$in][{index}]": kind for index, kind in enumerate(event_types)
        }
        # Older v1 servers supply a four-day floor unless created_at is explicit.
        # Nightscout's native v1 writes store it as a UTC ISO string.
        query["find[created_at][$gte]"] = "0001-01-01T00:00:00.000Z"
        query["find[created_at][$lte]"] = _v3_iso(now)
        # V1 treatment search has a count but no offset. Only a short response
        # completes the filtered history. Each larger read replaces its prefix.
        for count in _AGE_LEGACY_COUNTS:
            rows = await self._get(_V1_TREATMENTS, {**query, "count": str(count)})
            if (
                not isinstance(rows, list)
                or len(rows) > count
                or any(not isinstance(row, dict) for row in rows)
            ):
                raise NightscoutConnectionError("Invalid legacy Nightscout age history")
            if len(rows) < count:
                return rows
        raise NightscoutConnectionError("Legacy Nightscout age history bound exceeded")

    async def async_get_age_markers(
        self, event_types: tuple[str, ...], now: datetime,
    ) -> dict[str, AgeMarker]:
        """Read the latest nonfuture marker for each requested treatment type."""
        if not event_types:
            return {}
        if self._use_v3:
            rows = []
            query = {"eventType$in": "|".join(event_types)}
            async for page in self._v3_pages(_V3_TREATMENTS, query, _V3_PAGE_SIZE):
                rows.extend(page)
        else:
            rows = await self._legacy_age_rows(event_types, now)

        # V3 searches without a storage clock predicate to include mixed-origin
        # rows. Both modes use the event occurrence clock, not server write time.
        markers: dict[str, AgeMarker] = {}
        for _, row in _current_treatment_rows(rows):
            kind = row.get("eventType")
            if not isinstance(kind, str) or kind not in event_types:
                continue
            when = _v3_treatment_start(row) if self._use_v3 else treatment_start(row)
            if when is not None and when <= now and (kind not in markers or when > markers[kind].time):
                markers[kind] = AgeMarker(when, kind)
        return markers

    async def async_get_data(
        self, past: timedelta = timedelta(hours=48), ahead: timedelta = timedelta(days=62),
        *, calculated_only: bool = False,
    ) -> NightscoutData:
        """Fetch calculated values, or the standalone combined view by default."""
        props = await self._get(f"/api/v2/properties/{PROPERTIES}")
        if not isinstance(props, dict):
            raise NightscoutConnectionError("Unexpected properties response")
        data = parse_properties(props)
        if calculated_only:
            return data
        now = datetime.now(timezone.utc)
        if self._use_v3:
            _apply_v3_glucose(data, await self._v3_glucose(now, data.glucose_time, data.glucose))
        data.treatments = await self.async_get_treatments(now - past, now + ahead, issues=data.treatment_issues)
        return data

    @property
    def uses_v3(self) -> bool:
        """Whether this client established v3 collection access."""
        return self._use_v3

    @property
    def uses_api_secret(self) -> bool:
        return self._use_secret

    def set_uses_api_secret(self, value: bool) -> None:
        self._use_secret = value
        if value:
            self._use_v3 = False
            self._bearer = None
