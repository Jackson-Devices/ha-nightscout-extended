"""Nightscout API client and parsing.

Kept free of Home Assistant imports so the parsing can be tested on its own.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

MMOL_PER_MGDL = 1 / 18.0182

# Device plugins: their entities exist only where the site's enable list names the plugin (sensor.py).
DEVICE_PLUGINS = ("cage", "sage", "iage", "bage", "upbat", "pump", "openaps", "loop")
PROPERTIES = ",".join(("bgnow", "delta", "direction", "iob", "cob", "ar2", "basal", *DEVICE_PLUGINS))
# treatmentnotify.js isCurrent: a meter BG or treatment snoozes alarms while it is under 10 minutes old.
MBG_WINDOW_MS = 10 * 60 * 1000

# lib/levels.js level2Display, lower-cased: the levels plugins serve (lib/constants.json).
LEVELS = {2: "urgent", 1: "warning", 0: "info", -1: "low", -2: "lowest", -3: "none"}


class NightscoutAuthError(Exception):
    """The URL answered but rejected the credentials."""


class NightscoutConnectionError(Exception):
    """Nightscout could not be reached or answered with something unexpected."""


@dataclass(frozen=True)
class Pill:
    """One device value as the server's plugin computed it: the entity state and its attributes."""

    value: Any
    attrs: dict[str, Any]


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
    # As stored, for treatmentnotify's filters (lib/plugins/treatmentnotify.js): the insulin if it is a JSON number
    # (lodash isNumber, 0 included), and whether it is an announcement (isAnnouncement, JavaScript truthiness).
    insulin_number: float | None = None
    announcement: bool = False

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
    # The alarm the server's AR2 plugin raises (lib/plugins/ar2.js setProperties): its level (lib/constants.json
    # LEVEL_WARN 1, LEVEL_URGENT 2) and side ("high", "low" or "" when the forecast stays within the targets).
    forecast_alarm_level: int | None = None
    forecast_alarm_event: str | None = None
    # Nightscout's current-reading display shows the newest raw entry, error codes included.
    cgm_error_code: int | None = None
    # Nightscout's own change inputs (lib/plugins/bgnow.js calcDelta), for the card's change text.
    delta_display: str | None = None
    delta_recent_mean: float | None = None
    delta_previous_mean: float | None = None
    # The newest meter BG of the 10 minutes before the read (/api/v1/entries), for treatmentnotify's alarm snooze.
    mbg_time: datetime | None = None
    # Device plugins' values by entity key (parse_device_pills); a key is absent where the server served nothing.
    pills: dict[str, Pill] = field(default_factory=dict)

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
            # The change stays as served: stock's delta comes from the buckets of values above 39
            # (lib/plugins/bgnow.js:96, 142-180) and its page keeps showing it beside LOW or an error code
            # (bgnow.js updateVisualisation; lib/client/index.js updateCurrentSGV does not clear it).
            # The direction also stays as served: it already describes this newest SGV, 39 and error codes
            # included (lib/data/dataloader.js, lib/sandbox.js lastEntry), normalised on 15.0.9 and only
            # while current (lib/plugins/direction.js).

    iob = props.get("iob") or {}
    data.iob = _num(iob.get("iob"))
    data.iob_source = iob.get("source")

    cob = props.get("cob") or {}
    data.cob = _num(cob.get("cob"))
    data.cob_source = cob.get("source")

    basal = (props.get("basal") or {}).get("current") or {}
    data.basal = _num(basal.get("totalbasal"))

    ar2 = props.get("ar2") or {}
    level = ar2.get("level") if isinstance(ar2, dict) else None
    if type(level) is int and level in (1, 2):
        event = ar2.get("eventName")
        data.forecast_alarm_level = level
        data.forecast_alarm_event = event if event in ("high", "low") else ""

    predicted = ((props.get("ar2") or {}).get("forecast") or {}).get("predicted") or []
    for point in predicted:
        when, mgdl = _ms_to_dt(point.get("mills")), _num(point.get("mgdl"))
        if when is not None and mgdl is not None:
            data.forecast.append(ForecastPoint(when, mgdl))
    data.forecast.sort(key=lambda p: p.time)
    data.pills = parse_device_pills(props)
    return data


def _number(value: Any) -> float | int | None:
    """A served JSON number, unchanged; anything else (strings, booleans, NaN) is no number."""
    if type(value) in (int, float) and value == value and value not in (float("inf"), float("-inf")):
        return value
    return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _level(value: Any) -> str | None:
    return LEVELS.get(value) if type(value) is int else None


def _served_time(value: Any) -> str | None:
    """A served time (epoch milliseconds, or the ISO text a moment serializes to) as ISO 8601 UTC."""
    if type(value) in (int, float):
        when = _ms_to_dt(value)
        return when.isoformat() if when is not None else None
    if isinstance(value, str) and value:
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return when.astimezone(timezone.utc).isoformat() if when.tzinfo else None
    return None


def _age_pill(info: Any, **extra: Any) -> Pill | None:
    """cage, iage, bage and the chosen sage event: age in whole hours as the plugin computed it (moment diff)."""
    if not isinstance(info, dict) or type(info.get("found")) is not bool:
        return None
    found = info["found"]
    age = _number(info.get("age")) if found else None
    return Pill(age, {
        "changed_at": _served_time(info.get("treatmentDate")) if found else None,
        "site_display": _text(info.get("display")),
        "level": _level(info.get("level")),
        "notes": _text(info.get("notes")) if found else None,
        **extra,
    })


def _loop_pill(display: Any, last_loop: Any) -> Pill | None:
    if not isinstance(display, dict) or not isinstance(display.get("code"), str):
        return None
    return Pill(display["code"], {
        "symbol": _text(display.get("symbol")),
        "label": _text(display.get("label")),
        "last_loop": _served_time(last_loop),
    })


def parse_device_pills(props: dict[str, Any]) -> dict[str, Pill]:
    """The device plugins' values exactly as the server computed them for /api/v2/properties.

    Ages (lib/plugins/cannulaage.js, sensorage.js, insulinage.js, batteryage.js), the uploader battery
    (upbat.js), the pump (pump.js prepareData) and the closed loop (openaps.js, loop.js). Each value and text is
    passed through unchanged, so Home Assistant shows what the connected release shows; a value of the wrong type
    is no value.
    """
    pills: dict[str, Pill] = {}

    def put(key: str, pill: Pill | None) -> None:
        if pill is not None:
            pills[key] = pill

    put("cannula_age", _age_pill(props.get("cage")))
    put("insulin_age", _age_pill(props.get("iage")))
    put("pump_battery_age", _age_pill(props.get("bage")))
    sage = props.get("sage")
    if isinstance(sage, dict) and sage.get("min") in ("Sensor Start", "Sensor Change"):
        put("sensor_age", _age_pill(sage.get(sage["min"]), event=sage["min"]))

    upbat = props.get("upbat")
    if isinstance(upbat, dict):
        lowest = upbat.get("min") if isinstance(upbat.get("min"), dict) else {}
        put("uploader_battery", Pill(_number(lowest.get("battery")), {
            "site_display": _text(upbat.get("display")),
            "voltage": _number(lowest.get("voltage")),
            "level": _number(upbat.get("level")),
            "status": _text(upbat.get("status")),
        }))

    pump = props.get("pump")
    data = pump.get("data") if isinstance(pump, dict) else None
    if isinstance(data, dict):
        reservoir = data.get("reservoir") if isinstance(data.get("reservoir"), dict) else None
        battery = data.get("battery") if isinstance(data.get("battery"), dict) else None
        status = data.get("status") if isinstance(data.get("status"), dict) else None
        clock = data.get("clock") if isinstance(data.get("clock"), dict) else None
        put("pump_reservoir", Pill(_number(reservoir.get("value")) if reservoir else None, {
            "site_display": _text(reservoir.get("display")) if reservoir else None,
            "level": _level(reservoir.get("level")) if reservoir else None,
        }))
        unit = battery.get("unit") if battery else None
        put("pump_battery", Pill(_number(battery.get("value")) if unit == "percent" else None, {
            "site_display": _text(battery.get("display")) if battery else None,
            "voltage": _number(battery.get("value")) if unit == "volts" else None,
            "level": _level(battery.get("level")) if battery else None,
        }))
        put("pump_status", Pill(_text(status.get("value")) if status else None, {
            "pump_clock": _served_time(clock.get("value")) if clock else None,
            "clock_display": _text(clock.get("display")) if clock else None,
            "level": _level(data.get("level")),
            "title": _text(data.get("title")),
            "manufacturer": _text(data.get("manufacturer")),
            "model": _text(data.get("model")),
        }))

    openaps = props.get("openaps")
    if isinstance(openaps, dict):
        put("openaps_status", _loop_pill(openaps.get("status"), openaps.get("lastLoopMoment")))
    loop = props.get("loop")
    if isinstance(loop, dict):
        last = loop.get("lastLoop")
        put("loop_status", _loop_pill(loop.get("display"), last.get("timestamp") if isinstance(last, dict) else None))
    return pills


def _js_truthy(value: Any) -> bool:
    """JavaScript truthiness of a JSON value: false, 0, NaN, "" and null are falsy, everything else truthy."""
    if value is None or value is False or value == "":
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == value and value != 0
    return True


def parse_mbg_time(rows: Any, now: datetime) -> datetime | None:
    """The time of the newest meter BG at or before `now` in an /api/v1/entries response, else None.

    The server counts every entry whose `mbg` is truthy as a meter BG, whatever its type, at its `date`
    (lib/data/dataloader.js loadEntries), and takes the newest not in the future (sandbox.js lastEntry).
    """
    if not isinstance(rows, list):
        raise NightscoutConnectionError("Unexpected entries response")
    times = [when for row in rows
             if isinstance(row, dict) and _js_truthy(row.get("mbg"))
             and isinstance(row.get("date"), (int, float)) and not isinstance(row.get("date"), bool)
             and (when := _ms_to_dt(row["date"])) is not None and when <= now]
    return max(times, default=None)


def _parse_time(item: dict[str, Any]) -> datetime | None:
    created = item.get("created_at")
    if isinstance(created, str) and created:
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return _ms_to_dt(item.get("mills") or item.get("date"))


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
                insulin_number=_number(item.get("insulin")),
                announcement=_js_truthy(item.get("isAnnouncement")),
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
            "/api/v1/treatments.json",
            {
                "find[created_at][$gte]": _iso(start),
                "find[created_at][$lte]": _iso(end),
                "count": str(limit),
            },
        )
        return parse_treatments(items)

    async def async_get_data(
        self, past: timedelta = timedelta(hours=48), ahead: timedelta = timedelta(days=62)
    ) -> NightscoutData:
        props = await self._get(f"/api/v2/properties/{PROPERTIES}")
        if not isinstance(props, dict):
            raise NightscoutConnectionError("Unexpected properties response")
        now = datetime.now(timezone.utc)
        data = parse_properties(props, now=now)
        data.treatments = await self.async_get_treatments(now - past, now + ahead)
        # Only a meter BG under 10 minutes old snoozes alarms (treatmentnotify.js isCurrent), so read the entries of
        # those 10 minutes, every type: the server counts any entry with an mbg.
        now_ms = int(now.timestamp() * 1000)
        data.mbg_time = parse_mbg_time(await self._get("/api/v1/entries.json", {
            "find[date][$gte]": str(now_ms - MBG_WINDOW_MS), "find[date][$lte]": str(now_ms), "count": "1000"}), now)
        return data

    @property
    def uses_api_secret(self) -> bool:
        return self._use_secret

    def set_uses_api_secret(self, value: bool) -> None:
        self._use_secret = value
