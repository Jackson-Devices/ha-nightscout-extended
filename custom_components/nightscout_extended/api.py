"""Nightscout API client and parsing.

Kept free of Home Assistant imports so the parsing can be tested on its own.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

import aiohttp

from .treatment_time import treatment_end, treatment_start

_LOGGER = logging.getLogger(__name__)

MMOL_PER_MGDL = 1 / 18.0182

PROPERTIES = "bgnow,delta,direction,iob,cob,ar2,basal"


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


def _wire_treatment_amount(value: Any) -> float | None:
    """Stock v1 has already applied Number() and sends nonfinite quantities as null."""
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if value and isfinite(value) else None
    except OverflowError:
        return None


_TreatmentIssue = Callable[[str, str, str], None]


def parse_treatments(
    items: Any, *, on_issue: _TreatmentIssue | None = None,
) -> list[Treatment]:
    """Turn /api/v1/treatments.json into Treatments, oldest first."""
    out: list[Treatment] = []
    if not isinstance(items, list):
        return out
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            if on_issue is not None:
                on_issue("treatment_time_invalid", "row", str(index))
            continue
        record_id = str(item.get("_id") or item.get("identifier") or index)
        when = treatment_start(item)
        if when is None:
            if on_issue is not None:
                on_issue("treatment_time_invalid", "time", record_id)
            continue
        duration, end, invalid = treatment_end(item, when)
        notes = item.get("notes")
        carbs = _wire_treatment_amount(item.get("carbs"))
        insulin = _wire_treatment_amount(item.get("insulin"))
        for name, amount in (("carbs", carbs), ("insulin", insulin)):
            raw = item.get(name)
            if amount is None and raw is not None and (type(raw) not in (int, float) or raw != 0):
                invalid.append(name)
        if on_issue is not None:
            for name in invalid:
                on_issue("treatment_quantity_invalid", name, record_id)
        out.append(
            Treatment(
                uid=str(item.get("_id") or item.get("identifier") or f"{item.get('eventType')}-{when.isoformat()}"),
                time=when,
                event_type=str(item.get("eventType") or "Treatment"),
                carbs=carbs,
                insulin=insulin,
                notes=notes if isinstance(notes, str) and notes.strip() else None,
                entered_by=item.get("enteredBy") if isinstance(item.get("enteredBy"), str) else None,
                duration_min=duration,
                end_time=end,
            )
        )
    out.sort(key=lambda t: t.time)
    return out


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class NightscoutClient:
    """Reads a Nightscout site with an access token or the API secret."""

    def __init__(self, session: aiohttp.ClientSession, url: str, credential: str | None) -> None:
        self._session = session
        self.url = url.rstrip("/")
        self._credential = (credential or "").strip() or None
        self._use_secret = False
        self._treatment_warnings: set[tuple[str, str, str]] = set()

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

    async def _async_get_treatment_rows(self, start: datetime, end: datetime, limit: int) -> Any:
        return await self._get(
            "/api/v1/treatments.json",
            {
                "find[created_at][$gte]": _iso(start),
                "find[created_at][$lte]": _iso(end),
                "count": str(limit),
            },
        )
    async def async_get_treatments(self, start: datetime, end: datetime, limit: int = 1000) -> list[Treatment]:
        return parse_treatments(await self._async_get_treatment_rows(start, end, limit))

    def _parse_treatment_poll(self, items: Any, data: NightscoutData) -> list[Treatment]:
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

        if not isinstance(items, list):
            raise NightscoutConnectionError("treatment_response_invalid")
        treatments = parse_treatments(items, on_issue=note)
        self._treatment_warnings = seen
        if invalid_times:
            data.treatment_issues["treatment_time_invalid"] = invalid_times
        if quantities:
            data.treatment_issues["treatment_quantity_invalid"] = dict(quantities)
        return treatments

    async def async_get_data(
        self, past: timedelta = timedelta(hours=48), ahead: timedelta = timedelta(days=62)
    ) -> NightscoutData:
        props = await self._get(f"/api/v2/properties/{PROPERTIES}")
        if not isinstance(props, dict):
            raise NightscoutConnectionError("Unexpected properties response")
        now = datetime.now(timezone.utc)
        data = parse_properties(props, now=now)
        items = await self._async_get_treatment_rows(now - past, now + ahead, 1000)
        data.treatments = self._parse_treatment_poll(items, data)
        return data

    @property
    def uses_api_secret(self) -> bool:
        return self._use_secret

    def set_uses_api_secret(self, value: bool) -> None:
        self._use_secret = value
