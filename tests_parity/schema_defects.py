"""Where stock Nightscout's responses contradict its own published OpenAPI documents
(docs/parity/nightscout-versions.md, "Published-schema defects").

The parity suite checks every stock GET against the release's own lib/server/swagger.json and lib/api3/swagger.json
(stock_contract.py). Some differences are defects of those documents that every client meets with ordinary data;
each is listed here with its cause in the stock code. A difference that matches no entry is a new finding and fails
test_stock_get_responses_match_published_schema. On the gate every entry must be observed, so none goes stale.

Patterns match the checker's diagnostics in full: "<api> <path> (HTTP <status>): <part> #<instance> (<keyword>,
schema #<schema location>)". The checker never puts stored values or dynamic property names in them.
"""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class SchemaDefect:
    name: str
    pattern: re.Pattern[str]
    summary: str
    # Site profiles (tests_parity/stock.sh) on which the gate must show it; None means every profile.
    profiles: frozenset[str] | None = None

    def expected_on(self, profile: str) -> bool:
        return self.profiles is None or profile in self.profiles


def _defect(name: str, pattern: str, summary: str, profiles: tuple[str, ...] | None = None) -> SchemaDefect:
    return SchemaDefect(name, re.compile(pattern), summary, frozenset(profiles) if profiles else None)


DEFECTS = (
    _defect("P-1", r"v1 /status \(HTTP 200\): published response #/settings/timeFormat "
                   r"\(type, schema #/components/schemas/Settings/properties/timeFormat/type\)",
            "Settings.timeFormat is typed string with enum [12, 24]; stock serves the number (lib/settings.js "
            "timeFormat: 12, mapNumber)"),
    _defect("P-2", r"v1 /status \(HTTP 200\): published response #/settings/alarmTypes "
                   r"\(enum, schema #/components/schemas/Settings/properties/alarmTypes/enum\)",
            "Settings.alarmTypes puts enum ['simple', 'predict'] on the array itself, so no array matches; stock "
            "serves ['predict'] or ['simple'] (lib/settings.js prepareAlarmTypes)"),
    _defect("P-3", r"v1 /devicestatus/ \(HTTP 200\): published response #/\d+/loop "
                   r"\(type, schema #/components/schemas/Devicestatus/properties/loop/type\)",
            "Devicestatus.loop is typed string ('TODO: Fill Out Details'); Loop uploads an object"),
    _defect("P-4", r"v1 /treatments \(HTTP 200\): published response #/\d+/(carbs|insulin) "
                   r"\(type, schema #/components/schemas/Treatment/properties/\1/type\)"
                   r"|v3 /\{collection\} \(HTTP 200\): collection response #/result/\d+/(carbs|insulin) "
                   r"\(type, schema #/components/schemas/Treatment/allOf/1/properties/\2/type\)",
            "Treatment carbs and insulin are typed number; stock stores Number(undefined) for a treatment without "
            "them and serves null (lib/server/treatments.js), and serves a stored non-number unchanged"),
    _defect("P-5", r"v3 /\{collection\} \(HTTP 200\): collection response #/result/\d+ "
                   r"\(required, schema #/components/schemas/DocumentBase/required\)",
            "DocumentBase requires app and date; a document written through API v1 has no app"),
    _defect("P-6", r"v3 /\{collection\} \(HTTP 200\): published response #/result "
                   r"\((type|oneOf), schema #/components/schemas/DocumentArray/\1\)",
            "DocumentArray is typed object although result is an array, and is a oneOf of six array schemas that "
            "one result can match more than once"),
    _defect("P-7", r"v1 /status \(HTTP 200\): published response #/settings/alarmTimeago(Warn|Urgent)Mins "
                   r"\(type, schema #/components/schemas/Settings/properties/alarmTimeago\1Mins/type\)",
            "Settings.alarmTimeagoWarnMins and alarmTimeagoUrgentMins are typed number; lib/settings.js maps "
            "neither (valueMappers), so a site setting ALARM_TIMEAGO_WARN_MINS=20 is served the string '20'",
            profiles=("mgdl-custom",)),
)


def classify(differences: set[str]) -> tuple[dict[str, set[str]], set[str]]:
    """Split checker diagnostics into documented defects (by name) and new findings."""
    known: dict[str, set[str]] = {}
    unknown: set[str] = set()
    for difference in differences:
        matches = [defect.name for defect in DEFECTS if defect.pattern.fullmatch(difference)]
        if len(matches) > 1:
            raise AssertionError(f"{difference!r} matches several defects: {matches}")
        if matches:
            known.setdefault(matches[0], set()).add(difference)
        else:
            unknown.add(difference)
    return known, unknown
