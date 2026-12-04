"""Nightscout API client and parsing.

Kept free of Home Assistant imports so the parsing can be tested on its own.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

MMOL_PER_MGDL = 1 / 18.0182

PROPERTIES = "bgnow,delta,direction,iob,cob,ar2,basal"
_TREATMENTS_PATH = "/api/v1/treatments.json"
_CALENDAR_COUNTS = (1000, 10000)


class NightscoutAuthError(Exception):
    """The URL answered but rejected the credentials."""


class NightscoutConnectionError(Exception):
    """Nightscout could not be reached or answered with something unexpected."""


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

    def end_time(self, default_length: timedelta) -> datetime:
        """Use the visible point width for absent or unusable durations."""
        end = _duration_end(self.time, self.duration_min)
        if end is not None:
            return end
        time_left = datetime.max.replace(tzinfo=self.time.tzinfo) - self.time
        return self.time + min(default_length, time_left)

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
    alarm_glucose: float | None = None
    alarm_glucose_time: datetime | None = None
    forecast_source_time: datetime | None = None
    # Nightscout's current-reading display shows the newest raw entry, error codes included.
    cgm_error_code: int | None = None
    # Nightscout's own change inputs (lib/plugins/bgnow.js calcDelta), for the card's change text.
    delta_display: str | None = None
    delta_recent_mean: float | None = None
    delta_previous_mean: float | None = None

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
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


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

    bgnow = props.get("bgnow") or {}
    data.glucose = _num(bgnow.get("last"))
    data.glucose_time = _ms_to_dt(bgnow.get("mills"))
    # Nightscout AR2 starts from bgnow.mills, even if the raw reading is newer.
    data.forecast_source_time = data.glucose_time
    raw, raw_time = _latest_raw_sample(
        bgnow, now if now is not None else datetime.now(timezone.utc),
    )

    delta = props.get("delta") or {}
    data.delta = _num(delta.get("mgdl"))
    display = delta.get("display")
    data.delta_display = display if isinstance(display, str) and display else None
    data.delta_recent_mean = _num(bgnow.get("mean"))
    data.delta_previous_mean = _num(delta.get("mean5MinsAgo"))

    direction = props.get("direction") or {}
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

    iob = props.get("iob") or {}
    data.iob = _num(iob.get("iob"))
    data.iob_source = iob.get("source")

    cob = props.get("cob") or {}
    data.cob = _num(cob.get("cob"))
    data.cob_source = cob.get("source")

    basal = (props.get("basal") or {}).get("current") or {}
    data.basal = _num(basal.get("totalbasal"))

    predicted = ((props.get("ar2") or {}).get("forecast") or {}).get("predicted") or []
    for point in predicted:
        when, mgdl = _ms_to_dt(point.get("mills")), _num(point.get("mgdl"))
        if when is not None and mgdl is not None:
            data.forecast.append(ForecastPoint(when, mgdl))
    data.forecast.sort(key=lambda p: p.time)
    return data


def _parse_time(item: dict[str, Any]) -> datetime | None:
    created = item.get("created_at")
    if isinstance(created, str) and created:
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return _ms_to_dt(item.get("mills") or item.get("date"))


def _duration_end(start: datetime, minutes: float | None) -> datetime | None:
    if minutes is None or not math.isfinite(minutes) or minutes <= 0:
        return None
    try:
        return start + timedelta(minutes=minutes)
    except OverflowError:
        return None


def parse_treatments(items: Any) -> list[Treatment]:
    """Turn /api/v1/treatments.json into Treatments, oldest first. Unusable entries are skipped."""
    out: list[Treatment] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        when = _parse_time(item)
        if when is None:
            continue
        notes = item.get("notes")
        out.append(
            Treatment(
                uid=str(item.get("_id") or item.get("identifier") or f"{item.get('eventType')}-{when.isoformat()}"),
                time=when,
                event_type=str(item.get("eventType") or "Treatment"),
                carbs=_num(item.get("carbs")) or None,
                insulin=_num(item.get("insulin")) or None,
                notes=notes if isinstance(notes, str) and notes.strip() else None,
                entered_by=item.get("enteredBy") if isinstance(item.get("enteredBy"), str) else None,
                duration_min=_num(item.get("duration")) or None,
            )
        )
    out.sort(key=lambda t: t.time)
    return out


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _calendar_iso(dt: datetime) -> str:
    """Format an already UTC calendar bound at stock v1's storage precision."""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class NightscoutClient:
    """Reads a Nightscout site with an access token or the API secret."""

    def __init__(self, session: aiohttp.ClientSession, url: str, credential: str | None) -> None:
        self._session = session
        self.url = url.rstrip("/")
        self._credential = (credential or "").strip() or None
        self._use_secret = False

    def _auth(self) -> tuple[dict[str, str], dict[str, str]]:
        if not self._credential:
            return {}, {}
        if self._use_secret:
            digest = hashlib.sha1(self._credential.encode()).hexdigest()
            return {"api-secret": digest}, {}
        return {}, {"token": self._credential}

    async def _get(self, path: str, query: dict[str, str] | None = None) -> Any:
        headers, params = self._auth()
        params = {**(query or {}), **params}
        headers["Accept"] = "application/json"
        try:
            # No redirects: the token or API secret must never be sent to a host the user didn't enter.
            async with self._session.get(
                f"{self.url}{path}", headers=headers, params=params,
                timeout=aiohttp.ClientTimeout(total=20), allow_redirects=False,
            ) as resp:
                if resp.status in (401, 403):
                    raise NightscoutAuthError(f"HTTP {resp.status}")
                if 300 <= resp.status < 400:
                    target = resp.headers.get("Location", "another address")
                    raise NightscoutConnectionError(
                        f"Nightscout redirected to {self._redact(target)}; use that URL instead"
                    )
                if resp.status != 200:
                    raise NightscoutConnectionError(f"HTTP {resp.status} from {path}")
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            # aiohttp messages can include the request URL, which carries the token.
            raise NightscoutConnectionError(self._redact(f"{type(err).__name__}: {err}")) from None
        except ValueError:
            raise NightscoutConnectionError(f"Not JSON from {path}") from None

    def _redact(self, text: str) -> str:
        """Remove the credential (and its SHA-1) from text that may be logged."""
        if self._credential:
            text = text.replace(self._credential, "**REDACTED**")
            text = text.replace(hashlib.sha1(self._credential.encode()).hexdigest(), "**REDACTED**")
        return text

    async def async_get_status(self) -> dict[str, Any]:
        """Check the URL and credential. Tries the credential as a token, then as the API secret."""
        try:
            status = await self._get("/api/v1/status.json")
        except NightscoutAuthError:
            if not self._credential or self._use_secret:
                raise
            self._use_secret = True
            status = await self._get("/api/v1/status.json")
        if not isinstance(status, dict) or "settings" not in status:
            raise NightscoutConnectionError("This doesn't look like a Nightscout site")
        # Older Nightscout returns status without auth, so prove the credential on a protected call.
        await self._get("/api/v2/properties/bgnow")
        return status

    async def async_get_treatments(self, start: datetime, end: datetime, limit: int = 1000) -> list[Treatment]:
        items = await self._get(
            _TREATMENTS_PATH,
            {
                "find[created_at][$gte]": _iso(start),
                "find[created_at][$lte]": _iso(end),
                "count": str(limit),
            },
        )
        return parse_treatments(items)

    async def _calendar_rows(self, query: dict[str, str], count: int) -> list[dict[str, Any]]:
        rows = await self._get(_TREATMENTS_PATH, {**query, "count": str(count)})
        if not isinstance(rows, list) or len(rows) > count or any(not isinstance(row, dict) for row in rows):
            raise NightscoutConnectionError("Invalid legacy Nightscout calendar response")
        return rows

    async def _calendar_range(self, query: dict[str, str]) -> list[dict[str, Any]]:
        # Legacy v1 accepts count but has no offset. Require a short response.
        for count in _CALENDAR_COUNTS:
            rows = await self._calendar_rows(query, count)
            if len(rows) < count:
                return rows
        raise NightscoutConnectionError("Incomplete legacy Nightscout calendar range")

    async def _calendar_lookback(self, before: str, default_length: timedelta) -> timedelta:
        # Stock v1 leaves duration operands as strings. MongoDB's numeric type
        # selector and descending tuple sort expose the largest numeric durations.
        query = {
            "find[created_at][$lt]": before,
            "find[duration][$type]": "number",
            "sort[0][0]": "duration",
            "sort[0][1]": "desc",
        }
        minimum = default_length.total_seconds() / 60
        for count in (1, *_CALENDAR_COUNTS):
            rows = await self._calendar_rows(query, count)
            for row in rows:
                duration = row.get("duration")
                if type(duration) not in (int, float):
                    continue
                if math.isfinite(duration) and duration <= minimum:
                    return default_length
                when = _parse_time(row)
                if when is not None and (end := _duration_end(when, duration)) is not None:
                    return max(default_length, end - when)
            if len(rows) < count:
                return default_length
        raise NightscoutConnectionError("Incomplete legacy Nightscout duration search")

    async def async_get_calendar_treatments(
        self, start: datetime, end: datetime, default_length: timedelta,
    ) -> list[Treatment]:
        """Read treatments starting within or overlapping a calendar range."""
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if start >= end:
            return []

        available_history = start - datetime.min.replace(tzinfo=timezone.utc)
        brief_start = _calendar_iso(start - min(default_length, available_history))
        recent = await self._calendar_range({
            "find[created_at][$gte]": brief_start,
            "find[created_at][$lte]": _calendar_iso(end),
        })
        if available_history <= default_length:
            return parse_treatments(recent)

        lookback = await self._calendar_lookback(brief_start, default_length)
        earliest = _calendar_iso(start - min(lookback, available_history))
        if earliest == brief_start:
            return parse_treatments(recent)

        earlier = await self._calendar_range({
            "find[created_at][$gte]": earliest,
            "find[created_at][$lt]": brief_start,
            "find[duration][$type]": "number",
        })
        # The ranges are disjoint. Keep the newer-window copy if a record's
        # timestamp was edited between reads. Preserve distinct anonymous rows.
        recent_ids = {
            str(uid) for row in recent if (uid := row.get("_id") or row.get("identifier"))
        }
        earlier = [
            row for row in earlier
            if str(row.get("_id") or row.get("identifier")) not in recent_ids
        ]
        return parse_treatments(earlier + recent)

    async def async_get_data(
        self, past: timedelta = timedelta(hours=48), ahead: timedelta = timedelta(days=62)
    ) -> NightscoutData:
        props = await self._get(f"/api/v2/properties/{PROPERTIES}")
        if not isinstance(props, dict):
            raise NightscoutConnectionError("Unexpected properties response")
        now = datetime.now(timezone.utc)
        data = parse_properties(props, now=now)
        data.treatments = await self.async_get_treatments(now - past, now + ahead)
        return data

    @property
    def uses_api_secret(self) -> bool:
        return self._use_secret

    def set_uses_api_secret(self, value: bool) -> None:
        self._use_secret = value
