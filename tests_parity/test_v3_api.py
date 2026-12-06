"""API v3 against stock Nightscout: every published operation, its validation, permissions and error replies.

The integration does not yet read through v3 (test_candidate_modes.py), so these tests pin what stock serves,
so that a v3 client can be checked against it. Expected statuses and messages come from Nightscout 15.0.9's
lib/api3 (cited per test as file:line in that release). Run against another release, a failure records how
that release differs; tests_parity/compatibility.py turns those results into the compatibility table.

The module parks every v3 collection (version_stock.parked_collections), so it sees only its own documents,
and creates its own subjects with built-in roles (lib/authorization/storage.js:230-238). A token's permissions
are its subject's roles PLUS the site's AUTH_DEFAULT_ROLES (lib/authorization/index.js resolveAccessToken:
`resolved.shiros.concat(defaultShiros)`), so expected permissions are computed from the default roles the
server publishes in /api/v1/status.json settings.authDefaultRoles, never assumed.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
import http.client
import json
from pathlib import Path
import re
from urllib.parse import quote, urlencode
import uuid

import pytest

from .conftest import BASE_URL, PORT
from .compatibility import markers_in
from .version_stock import (
    AUTH_REQUEST, STOCK_VERSION, SUBJECTS, _allow_stock_loopback, iso, millis, parked_collections, request, require,
)

COLLECTIONS = ("devicestatus", "entries", "food", "profile", "settings", "treatments")
APP = "parity-v3"
# lib/api3/const.json (15.0.9)
MSG = {
    "body": "Bad or missing request body",
    "identifier": "Bad or missing identifier field",
    "date": "Bad or missing date field",
    "utc": "Bad or missing utcOffset field",
    "app": "Bad or missing app field",
    "limit": "Parameter limit out of tolerance",
    "skip": "Parameter skip out of tolerance",
    "sort": "Parameters sort and sort_desc cannot be combined",
    "operator": "Unsupported filter operator {0}",
    "immutable": "Field {0} cannot be modified by the client",
    "no_token": "Missing or bad access token or JWT",
    "bad_token": "Bad access token or JWT",
    "permission": "Missing permission {0}",
    "operation": "Bad operation or collection",
    "format": "Unsupported output format requested",
    "readonly": "Trying to modify read-only document",
    "last_modified": "Bad or missing Last-Modified header/parameter",
}
MIN_TIMESTAMP = 946684800000
NS_UUID = uuid.UUID(bytes=b"NightscoutRocks!")  # lib/api3/shared/operationTools.js:5


# lib/authorization/storage.js:230-238 (15.0.9)
ROLE_PERMISSIONS = {
    "admin": ["*"], "denied": [], "status-only": ["api:status:read"], "readable": ["*:*:read"],
    "careportal": ["api:treatments:create"], "devicestatus-upload": ["api:devicestatus:create"],
    "activity": ["api:activity:create"],
}


def shiro_trie(grants: list[str]) -> dict:
    """shiro-trie 0.4 index.js ShiroTrie.prototype.add and _add, for grants without commas (all built-in roles)."""
    trie: dict = {}
    for grant in grants:
        require("," not in grant, "comma grants are not modelled")
        parts = grant.split(":")
        if parts[-1] == "*":
            parts = parts[:-1]
        node = trie
        for part in parts:
            if part not in node:
                node[part] = {}
            elif "*" in node and not node["*"]:
                break
            node = node[part]
        else:
            node["*"] = {}
    return trie


def shiro_check(node: dict, want: list[str]) -> bool:
    """shiro-trie index.js _check, line for line (an implicit '*' is appended to the wanted permission)."""
    if not want or want[-1] != "*":
        want = [*want, "*"]
    for index, part in enumerate(want):
        if "*" in node and not node["*"]:
            return True
        if "*" in node and part != "*" and part in node:
            return shiro_check(node["*"], want[index + 1:]) or shiro_check(node[part], want[index + 1:])
        if "*" in node:
            node = node["*"]
        elif part in node:
            node = node[part]
        else:
            return False
    return True


def shiro_allows(granted: str, permission: str) -> bool:
    return shiro_check(shiro_trie([granted]), permission.split(":"))


def default_roles() -> list[str]:
    """lib/authorization/defaultroles.js parse: split on ',', ' ' or ':'."""
    status, _, body = request("/api/v1/status.json")
    require(status == 200, "v1 status unavailable")
    return [role for role in re.split(r"[, :]", body["settings"].get("authDefaultRoles") or "") if role]


def allowed(roles: list[str], permission: str) -> bool:
    """security.js checkPermission: any one role's trie (authorization/storage.js roleToShiro) allows it."""
    every = [*roles, *default_roles()]
    unknown = [r for r in every if r not in ROLE_PERMISSIONS]
    require(not unknown, f"no permission table for roles {unknown}")
    return any(shiro_check(shiro_trie(ROLE_PERMISSIONS[r]), permission.split(":")) for r in every)


def role_list(role: str) -> list[str]:
    return [] if role == "none" else [role]


def expected_permissions(role: str) -> dict[str, str]:
    """lib/api3/specific/status.js:14-46 (15.0.9; same in 14.2.6): letters c, r, u, d, empty collections omitted.

    STOCK DEFECT, modelled exactly: `for (let col in cols)` iterates the collection NAMES, so permsForCol reads
    `col.colName` of a string, which is undefined, and every collection is checked as 'api:undefined:<op>'.
    The reported map is therefore the same letters for every collection, whatever the per-collection grants:
    careportal ('api:treatments:create') shows no 'c' on treatments even though it can create there.
    """
    roles = role_list(role)
    out = {}
    for collection in COLLECTIONS:
        letters = "".join(letter for letter, op in zip("crud", ("create", "read", "update", "delete"))
                          if allowed(roles, f"api:undefined:{op}"))
        if letters:
            out[collection] = letters
    return out


# ---- transport ----------------------------------------------------------------------------------------------


class Reply:
    def __init__(self, status: int, headers: dict[str, str], raw: bytes):
        self.status, self.headers, self.raw = status, headers, raw
        try:
            self.body = json.loads(raw) if raw else None
        except ValueError:
            self.body = None

    def __repr__(self):
        return f"<{self.status} {self.raw[:300]!r}>"


def call(method: str, path: str, *, token: str | None = None, params: dict | None = None, body: object = None,
         headers: dict[str, str] | None = None, raw_body: bytes | None = None) -> Reply:
    require(BASE_URL == f"http://127.0.0.1:{PORT}", "stock fixture must bind to loopback")
    send = {"Accept": "application/json", **(headers or {})}
    if token is not None:
        send["Authorization"] = f"Bearer {token}"
    data = raw_body
    if body is not None:
        data = json.dumps(body).encode()
        send["Content-Type"] = "application/json"
    target = path + ("?" + urlencode(params) if params else "")
    with _allow_stock_loopback():
        connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
        try:
            connection.request(method, target, body=data, headers=send)
            response = connection.getresponse()
            return Reply(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read())
        finally:
            connection.close()


# ---- subjects and fixtures ------------------------------------------------------------------------------------


@contextmanager
def subject(stock, roles: list[str]):
    name = f"parity-v3-{'-'.join(roles) or 'none'}-{uuid.uuid4().hex[:12]}"
    status, _, _ = request(SUBJECTS, method="POST", headers=stock.setup_headers, body={"name": name, "roles": roles})
    require(status == 200, f"could not create subject with roles {roles}")
    try:
        status, _, rows = request(SUBJECTS, headers=stock.setup_headers)
        row = next(r for r in rows if r.get("name") == name)
        status, _, exchange = request(f"{AUTH_REQUEST}/{quote(row['accessToken'], safe='')}")
        require(status == 200 and isinstance(exchange.get("token"), str), "token exchange failed")
        yield {"name": name, "token": exchange["token"], "id": row["_id"]}
    finally:
        status, _, rows = request(SUBJECTS, headers=stock.setup_headers)
        for r in rows or []:
            if r.get("name") == name:
                request(f"{SUBJECTS}/{r['_id']}", method="DELETE", headers=stock.setup_headers)


@pytest.fixture(scope="module", autouse=True)
def _serves_v3_3x(native_lib):
    """These tests describe API v3 3.0.x as 15.0.9 serves it; they check the server, not Home Assistant, which
    reads v1 and v2. 14.1.0 serves 3.0.0-alpha instead (D-27: TLS and a Date header required, no envelope), so
    there is no 3.0.x API to check; test_version_devices.py asserts what that release does with a v3 upload."""
    if not markers_in(native_lib.parent)["D-27"]:
        pytest.skip(f"Nightscout {STOCK_VERSION} serves API v3 3.0.0-alpha, not 3.0.x (D-27)")
    yield


@pytest.fixture(scope="module")
def v3(stock):
    with ExitStack() as stack:
        stack.enter_context(parked_collections(stock, COLLECTIONS))
        tokens = {role: stack.enter_context(subject(stock, role_list(role)))
                  for role in ("admin", "readable", "careportal", "denied", "none")}
        yield tokens


@pytest.fixture
def admin(v3):
    return v3["admin"]["token"]


def now_ms() -> int:
    return millis(datetime.now(UTC))


def treatment(**fields) -> dict:
    when = fields.pop("date", now_ms() - 60_000)
    return {"date": when, "app": APP, "eventType": "Correction Bolus", "insulin": 1.5, "device": "parity-pump",
            **fields}


def create(token: str, collection: str, doc: dict) -> Reply:
    return call("POST", f"/api/v3/{collection}", token=token, body=doc)


def created(token: str, collection: str, doc: dict) -> str:
    reply = create(token, collection, doc)
    assert reply.status == 201, reply
    return reply.body["identifier"]


def read(token: str, collection: str, identifier: str, **kwargs) -> Reply:
    return call("GET", f"/api/v3/{collection}/{identifier}", token=token, **kwargs)


def search(token: str, collection: str, **params) -> Reply:
    return call("GET", f"/api/v3/{collection}", token=token, params=params)


def ids(reply: Reply) -> list[str]:
    assert reply.status == 200, reply
    return [doc["identifier"] for doc in reply.body["result"]]


def assert_error(reply: Reply, status: int, message: str | None = None) -> None:
    """lib/api3/shared/operationTools.js:30-48: {status, message?}."""
    assert reply.status == status, reply
    assert reply.body is not None and reply.body.get("status") == status, reply
    if message is None:
        assert "message" not in reply.body, reply
    else:
        assert reply.body.get("message") == message, reply


def http_date(ms: int) -> str:
    return format_datetime(datetime.fromtimestamp(ms / 1000, UTC), usegmt=True)


# ---- version, status, lastModified ----------------------------------------------------------------------------


def test_version_needs_no_token_and_reports_the_running_release(native_lib):
    """lib/api3/specific/version.js, storageTools.getVersionInfo: version, apiVersion, srvDate, storage."""
    reply = call("GET", "/api/v3/version")
    assert reply.status == 200, reply
    result = reply.body["result"]
    const = json.loads((Path(native_lib) / "api3" / "const.json").read_text())
    assert result["version"] == STOCK_VERSION
    assert result["apiVersion"] == const["API3_VERSION"]
    assert abs(result["srvDate"] - now_ms()) < 60_000
    assert result["storage"]["storage"] == "mongodb"
    assert isinstance(result["storage"]["version"], str) and result["storage"]["version"]


@pytest.mark.parametrize(("headers", "message"), [
    ({}, "no_token"),
    ({"Authorization": "Bearer not-a-jwt"}, "bad_token"),
    ({"Authorization": "Basic abc"}, "no_token"),
])
def test_status_rejects_missing_or_bad_tokens(v3, headers, message):
    """lib/api3/security.js:20-40: no Bearer token is 401 'Missing or bad...', an unresolvable one 'Bad...'."""
    assert_error(call("GET", "/api/v3/status", headers=headers), 401, MSG[message])


def test_permission_model_matches_the_published_roles():
    """Guards the model the role tests rely on: with no default roles, careportal can only create treatments."""
    assert shiro_allows("*", "api:treatments:delete")
    assert shiro_allows("*:*:read", "api:entries:read") and not shiro_allows("*:*:read", "api:entries:create")
    assert shiro_allows("api:treatments:create", "api:treatments:create")
    assert not shiro_allows("api:treatments:create", "api:entries:create")
    assert not shiro_allows("api:treatments:create", "api:treatments")
    assert not shiro_allows("api:treatments:create", "api:undefined:create")
    assert shiro_allows("*:*:read", "api:undefined:read")
    assert shiro_allows("api", "api:treatments:create") and shiro_allows("api:*", "api:entries:read")


def test_status_does_not_report_per_collection_grants(v3):
    """The status.js defect, shown directly: careportal creates treatments (201) yet status reports no 'c'."""
    token = v3["careportal"]["token"]
    assert create(token, "treatments", treatment(date=now_ms() - 470_000)).status == 201
    assert "c" not in call("GET", "/api/v3/status", token=token).body["result"]["apiPermissions"].get("treatments", "")


@pytest.mark.parametrize("role", ["admin", "readable", "careportal", "denied", "none"])
def test_status_lists_permissions_per_collection(v3, role):
    """lib/api3/specific/status.js:14-46: c/r/u/d per collection, collections with none left out; the token
    carries its roles plus AUTH_DEFAULT_ROLES (authorization/index.js resolveAccessToken)."""
    reply = call("GET", "/api/v3/status", token=v3[role]["token"])
    assert reply.status == 200, reply
    assert reply.body["result"]["apiPermissions"] == expected_permissions(role)
    assert reply.body["result"]["version"] == STOCK_VERSION


def test_last_modified_moves_with_each_write(v3, admin):
    """lib/api3/specific/lastModified.js: per-collection newest srvModified."""
    before = call("GET", "/api/v3/lastModified", token=v3["readable"]["token"])
    assert before.status == 200, before
    reply = create(admin, "treatments", treatment(notes="lastModified"))
    assert reply.status == 201, reply
    after = call("GET", "/api/v3/lastModified", token=v3["readable"]["token"]).body["result"]
    assert after["collections"]["treatments"] == reply.body["lastModified"]
    assert abs(after["srvDate"] - now_ms()) < 60_000


def test_unknown_collection_is_404(admin):
    """lib/api3/index.js: unmatched route -> 'Bad operation or collection'."""
    assert_error(call("GET", "/api/v3/nonexistent", token=admin), 404, MSG["operation"])


# ---- create ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("collection", ["treatments", "entries", "devicestatus", "food", "profile", "settings"])
def test_create_returns_201_identifier_location_and_stamps(v3, admin, collection):
    """lib/api3/generic/create/insert.js:20-52: 201 {identifier, lastModified}, Location, Last-Modified,
    srvCreated == srvModified, subject = token subject; collection.js parseDate adds utcOffset and created_at."""
    when = now_ms() - 120_000
    doc = {"date": when, "app": APP, "device": f"parity-{collection}", "notes": f"create {collection}"}
    if collection == "entries":
        doc.update(type="sgv", sgv=123)
    reply = create(admin, collection, doc)
    assert reply.status == 201, reply
    identifier, stamp = reply.body["identifier"], reply.body["lastModified"]
    assert reply.body["status"] == 201
    assert reply.headers["location"] == f"/api/v3/{collection}/{identifier}"
    assert reply.headers["last-modified"] == http_date(stamp)
    stored = read(admin, collection, identifier)
    assert stored.status == 200, stored
    doc_out = stored.body["result"]
    assert doc_out["identifier"] == identifier
    assert doc_out["srvCreated"] == doc_out["srvModified"] == stamp
    assert doc_out["subject"] == v3["admin"]["name"]
    assert doc_out["date"] == when and doc_out["utcOffset"] == 0
    assert doc_out["created_at"] == iso(datetime.fromtimestamp(when / 1000, UTC))
    assert doc_out["notes"] == doc["notes"]


def test_create_computes_identifier_when_absent(admin):
    """operationTools.js:96-121: uuid v5 of '<device>_<date>[_<eventType>]' in the 'NightscoutRocks!' namespace."""
    doc = treatment(date=now_ms() - 180_000)
    identifier = created(admin, "treatments", doc)
    assert identifier == str(uuid.uuid5(NS_UUID, f"{doc['device']}_{doc['date']}_{doc['eventType']}"))


def test_create_parses_iso_date_and_keeps_utc_offset(admin):
    """collection.js parseDate: an ISO date becomes epoch ms; a sent utcOffset is kept."""
    when = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=4)
    identifier = created(admin, "treatments", treatment(date=iso(when), utcOffset=60))
    doc = read(admin, "treatments", identifier).body["result"]
    assert doc["date"] == millis(when) and doc["utcOffset"] == 60


@pytest.mark.parametrize(("change", "message"), [
    ({"date": None}, "date"),
    ({"date": MIN_TIMESTAMP}, "date"),
    ({"date": "not a date"}, "date"),
    ({"utcOffset": 1441}, "utc"),
    ({"utcOffset": -1441}, "utc"),
    ({"utcOffset": "60"}, "utc"),
    ({"app": None}, "app"),
    ({"app": "   "}, "app"),
    ({"identifier": 12345}, "identifier"),
    ({"identifier": "   "}, "identifier"),
])
def test_create_rejects_invalid_common_fields(admin, change, message):
    """create/validate.js and operationTools.js validateCommon (date > 946684800000, -1440 <= utcOffset <= 1440,
    non-blank app, string identifier)."""
    doc = treatment(date=now_ms() - 240_000)
    for key, value in change.items():
        if value is None:
            doc.pop(key, None)
        else:
            doc[key] = value
    assert_error(create(admin, "treatments", doc), 400, MSG[message])


@pytest.mark.parametrize("body", [{}, None])
def test_create_rejects_an_empty_body(admin, body):
    """create/operation.js:20-22."""
    reply = call("POST", "/api/v3/treatments", token=admin, raw_body=b"{}" if body == {} else b"",
                 headers={"Content-Type": "application/json"})
    assert_error(reply, 400, MSG["body"])


def test_create_same_identifier_deduplicates(admin):
    """create/operation.js:44-50 and update/replace.js: same identifier -> 200, isDeduplication, same identifier."""
    doc = treatment(date=now_ms() - 300_000, notes="first")
    identifier = created(admin, "treatments", doc)
    again = create(admin, "treatments", {**doc, "identifier": identifier, "notes": "second"})
    assert again.status == 200, again
    assert again.body["identifier"] == identifier and again.body["isDeduplication"] is True
    assert "deduplicatedIdentifier" not in again.body
    assert read(admin, "treatments", identifier).body["result"]["notes"] == "second"


def v1_upload(stock, collection: str, doc: dict) -> dict:
    """POST through API v1 (no identifier stored), then read the stored record back by its _id."""
    status, _, body = request(f"/api/v1/{collection}", method="POST", headers=stock.setup_headers, body=[doc])
    require(status == 200 and body, f"v1 upload to {collection} failed: {status} {body}")
    return body[0]


def test_fallback_fields_deduplicate_against_a_v1_record(stock, admin):
    """storage/mongoCollection/utils.js:191-210: when every dedupFallbackField (treatments: created_at +
    eventType) matches a stored record WITHOUT an identifier, create replaces it (replace.js): 200,
    isDeduplication, deduplicatedIdentifier = the stored record's _id (the v1 identifier fallback)."""
    when = datetime.fromtimestamp((now_ms() - 360_000) // 1000, UTC)
    old = v1_upload(stock, "treatments", {"created_at": iso(when), "eventType": "Correction Bolus", "insulin": 1,
                                          "enteredBy": "parity"})
    reply = create(admin, "treatments", treatment(date=millis(when), identifier="parity-dedup-new"))
    assert reply.status == 200, reply
    assert reply.body["identifier"] == "parity-dedup-new" and reply.body["isDeduplication"] is True
    assert reply.body["deduplicatedIdentifier"] == old["_id"]
    stored = search(admin, "treatments", **{"created_at$eq": iso(when)})
    assert ids(stored) == ["parity-dedup-new"]


def test_fallback_fields_ignore_records_that_have_an_identifier(admin):
    """utils.js:208 `identifier: {$exists: false}`: two v3 documents with equal created_at + eventType but
    different identifiers are both kept."""
    when = now_ms() - 370_000
    first = created(admin, "treatments", treatment(date=when, identifier="parity-dedup-a"))
    second = created(admin, "treatments", treatment(date=when, identifier="parity-dedup-b"))
    assert {first, second} == {"parity-dedup-a", "parity-dedup-b"}


def test_entries_deduplicate_against_a_v1_entry_on_date_and_type(stock, admin):
    """setup.js entries dedupFallbackFields date + type."""
    when = now_ms() - 420_000
    stamp = iso(datetime.fromtimestamp(when / 1000, UTC))
    old = v1_upload(stock, "entries", {"date": when, "dateString": stamp, "sysTime": stamp, "type": "sgv",
                                       "sgv": 100, "device": "parity-cgm"})
    reply = create(admin, "entries", {"date": when, "app": APP, "type": "sgv", "sgv": 101, "device": "parity-cgm",
                                      "identifier": "parity-entry-dup"})
    assert reply.status == 200, reply
    assert reply.body["deduplicatedIdentifier"] == old["_id"] and reply.body["isDeduplication"] is True
    assert read(admin, "entries", "parity-entry-dup").body["result"]["sgv"] == 101


def test_deduplication_keeps_the_stored_device(stock, admin):
    """update/validate.js isSameAsStored: device recorded by v1 cannot change on a deduplicating create."""
    when = now_ms() - 425_000
    stamp = iso(datetime.fromtimestamp(when / 1000, UTC))
    v1_upload(stock, "entries", {"date": when, "dateString": stamp, "sysTime": stamp, "type": "sgv", "sgv": 100,
                                 "device": "parity-cgm-a"})
    reply = create(admin, "entries", {"date": when, "app": APP, "type": "sgv", "sgv": 101, "device": "parity-cgm-b"})
    assert_error(reply, 400, MSG["immutable"].format("device"))


def test_deduplication_needs_update_permission(v3, admin):
    """create/operation.js:29-34 lets a create-only token in; replace.js:23 then demands update on a match."""
    doc = treatment(date=now_ms() - 430_000, identifier="parity-dedup-careportal")
    created(admin, "treatments", doc)
    reply = create(v3["careportal"]["token"], "treatments", doc)
    if allowed(["careportal"], "api:treatments:update"):
        assert reply.status == 200, reply
    else:
        assert_error(reply, 403, MSG["permission"].format("api:treatments:update"))


@pytest.mark.parametrize(("role", "status", "message"), [
    ("readable", 403, "Missing permission api:treatments:create"),
    ("denied", 403, "Missing permission api:treatments:create"),
])
def test_create_needs_create_permission(v3, role, status, message):
    """create/operation.js:28-34: neither create nor update -> 403 for create."""
    assert_error(create(v3[role]["token"], "treatments", treatment()), status, message)


def test_careportal_role_can_create_treatments_only(v3):
    token = v3["careportal"]["token"]
    assert create(token, "treatments", treatment(date=now_ms() - 480_000)).status == 201
    assert_error(create(token, "entries", {"date": now_ms(), "app": APP, "type": "sgv", "sgv": 99}), 403,
                 "Missing permission api:entries:create")


def test_create_without_token_is_401():
    assert_error(call("POST", "/api/v3/treatments", body=treatment()), 401, MSG["no_token"])


# ---- read ------------------------------------------------------------------------------------------------------


def test_read_conditional_get(admin):
    """read/operation.js:24-32: Last-Modified header; If-Modified-Since at or after it -> 304 with no body."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 540_000))
    first = read(admin, "treatments", identifier)
    stamp = first.body["result"]["srvModified"]
    assert first.headers["last-modified"] == http_date(stamp)
    later = read(admin, "treatments", identifier, headers={"If-Modified-Since": http_date(stamp + 1000)})
    assert later.status == 304 and later.raw == b""
    same = read(admin, "treatments", identifier, headers={"If-Modified-Since": http_date(stamp)})
    assert same.status == 304
    earlier = read(admin, "treatments", identifier, headers={"If-Modified-Since": http_date(stamp - 2000)})
    assert earlier.status == 200 and earlier.body["result"]["identifier"] == identifier


def test_read_missing_is_404(admin):
    """read/operation.js:18-20: {status: 404} and no message."""
    assert_error(read(admin, "treatments", "parity-does-not-exist"), 404)


def test_read_fields_projection(admin):
    """shared/fieldsProjector.js: fields=a,b keeps only those keys; _all keeps everything."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 600_000, carbs=12))
    only = read(admin, "treatments", identifier, params={"fields": "insulin,carbs"}).body["result"]
    assert only == {"insulin": 1.5, "carbs": 12}
    everything = read(admin, "treatments", identifier, params={"fields": "_all"}).body["result"]
    assert everything["identifier"] == identifier and everything["app"] == APP


@pytest.mark.parametrize("role", ["readable", "careportal", "denied", "none"])
def test_read_needs_read_permission(v3, admin, role):
    identifier = created(admin, "treatments", treatment(date=now_ms() - 660_000 - len(role)))
    reply = read(v3[role]["token"], "treatments", identifier)
    if allowed(role_list(role), "api:treatments:read"):
        assert reply.status == 200 and reply.body["result"]["identifier"] == identifier, reply
    else:
        assert_error(reply, 403, MSG["permission"].format("api:treatments:read"))


@pytest.mark.parametrize(("accept", "status", "media"), [
    ("application/json", 200, "application/json"),
    ("text/csv", 200, "text/csv"),
    ("application/xml", 200, "application/xml"),
    ("image/png", 406, None),
])
def test_read_output_formats(admin, accept, status, media):
    """shared/renderer.js:101-109: json, csv and xml; anything else 406."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 720_000 - status))
    reply = read(admin, "treatments", identifier, headers={"Accept": accept})
    if status == 406:
        assert_error(reply, 406, MSG["format"])
    else:
        assert reply.status == 200 and reply.headers["content-type"].startswith(media), reply


# ---- update (PUT) ----------------------------------------------------------------------------------------------


def test_put_replaces_and_keeps_srv_created(v3, admin):
    """update/replace.js: 200 {lastModified}; the document is replaced; srvCreated kept; subject set."""
    doc = treatment(date=now_ms() - 780_000, carbs=10, notes="before")
    identifier = created(admin, "treatments", doc)
    before = read(admin, "treatments", identifier).body["result"]
    replacement = {key: value for key, value in doc.items() if key != "carbs"} | {"notes": "after"}
    reply = call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body=replacement)
    assert reply.status == 200 and set(reply.body) == {"status", "lastModified"}, reply
    after = read(admin, "treatments", identifier).body["result"]
    assert after["notes"] == "after" and "carbs" not in after
    assert after["srvCreated"] == before["srvCreated"] and after["srvModified"] == reply.body["lastModified"]
    assert after["subject"] == v3["admin"]["name"]


def test_put_unknown_identifier_inserts(admin):
    """update/operation.js:40-44: no stored document -> insert -> 201 with the path identifier."""
    reply = call("PUT", "/api/v3/treatments/parity-put-new", token=admin, body=treatment(date=now_ms() - 840_000))
    assert reply.status == 201 and reply.body["identifier"] == "parity-put-new", reply


@pytest.mark.parametrize("field", ["eventType", "device", "app", "date", "utcOffset"])
def test_put_cannot_change_immutable_fields(admin, field):
    """update/validate.js:34-48."""
    doc = treatment(date=now_ms() - 900_000 - len(field), utcOffset=0)
    identifier = created(admin, "treatments", doc)
    changed = {"eventType": "Meal Bolus", "device": "other", "app": "other", "date": doc["date"] + 1000,
               "utcOffset": 120}[field]
    reply = call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body={**doc, field: changed})
    assert_error(reply, 400, MSG["immutable"].format(field))


def test_put_if_unmodified_since(admin):
    """update/operation.js:52-58: stored newer than If-Unmodified-Since -> 412."""
    doc = treatment(date=now_ms() - 960_000)
    identifier = created(admin, "treatments", doc)
    stamp = read(admin, "treatments", identifier).body["result"]["srvModified"]
    stale = call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body=doc,
                 headers={"If-Unmodified-Since": http_date(stamp - 2000)})
    assert_error(stale, 412)
    fresh = call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body=doc,
                 headers={"If-Unmodified-Since": http_date(stamp + 1000)})
    assert fresh.status == 200, fresh


def test_put_read_only_document_is_422(stock, admin):
    """update/validate.js:37-40: isReadOnly/readOnly/readonly true -> 422."""
    doc = treatment(date=now_ms() - 1_020_000, isReadOnly=True)
    identifier = created(admin, "treatments", doc)
    assert_error(call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body=doc), 422, MSG["readonly"])


def test_put_needs_update_or_create_permission(v3, admin):
    identifier = created(admin, "treatments", treatment(date=now_ms() - 1_080_000))
    reply = call("PUT", f"/api/v3/treatments/{identifier}", token=v3["readable"]["token"], body=treatment())
    assert_error(reply, 403, "Missing permission api:treatments:update")


# ---- patch -----------------------------------------------------------------------------------------------------


def test_patch_merges_and_records_modified_by(v3, admin):
    """patch/operation.js applyPatch: 200 {status}; fields merged; modifiedBy; srvCreated unchanged."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 1_140_000, carbs=5))
    before = read(admin, "treatments", identifier).body["result"]
    reply = call("PATCH", f"/api/v3/treatments/{identifier}", token=admin, body={"carbs": 7, "notes": "patched"})
    assert reply.status == 200 and reply.body == {"status": 200}, reply
    after = read(admin, "treatments", identifier).body["result"]
    assert (after["carbs"], after["notes"], after["insulin"]) == (7, "patched", 1.5)
    assert after["modifiedBy"] == v3["admin"]["name"]
    assert after["srvCreated"] == before["srvCreated"] and after["srvModified"] > before["srvModified"]


@pytest.mark.parametrize(("case", "status", "message"), [
    ("immutable", 400, MSG["immutable"].format("eventType")),
    ("missing", 404, None),
    ("empty", 400, MSG["body"]),
    # update/validate.js:79-92 runs the immutable-field check before validateCommon, so a changed date or
    # utcOffset is 'cannot be modified', never 'Bad or missing date/utcOffset field'.
    ("bad_date", 400, MSG["immutable"].format("date")),
    ("bad_utc", 400, MSG["immutable"].format("utcOffset")),
])
def test_patch_rejections(admin, case, status, message):
    identifier = created(admin, "treatments", treatment(date=now_ms() - 1_200_000 - len(case)))
    target = "parity-missing" if case == "missing" else identifier
    body = {"immutable": {"eventType": "Meal Bolus"}, "missing": {"notes": "x"}, "empty": {},
            "bad_date": {"date": "x"}, "bad_utc": {"utcOffset": 5000}}[case]
    assert_error(call("PATCH", f"/api/v3/treatments/{target}", token=admin, body=body), status, message)


def test_patch_accepts_the_stored_date_unchanged(admin):
    """update/validate.js isSameAsStored: an immutable field sent with its stored value is not a change."""
    doc = treatment(date=now_ms() - 1_230_000)
    identifier = created(admin, "treatments", doc)
    reply = call("PATCH", f"/api/v3/treatments/{identifier}", token=admin, body={"date": doc["date"], "notes": "x"})
    assert reply.status == 200, reply


def test_patch_of_a_v1_record_validates_a_first_app(stock, admin):
    """isSameAsStored accepts a first app on a record v1 stored without one, then validateCommon (isPatching)
    rejects a blank one: 'Bad or missing app field'. A real app is accepted."""
    when = datetime.fromtimestamp((now_ms() - 1_240_000) // 1000, UTC)
    old = v1_upload(stock, "treatments", {"created_at": iso(when), "eventType": "Note", "notes": "v1",
                                          "enteredBy": "parity"})
    path = f"/api/v3/treatments/{old['_id']}"
    assert_error(call("PATCH", path, token=admin, body={"app": "   "}), 400, MSG["app"])
    assert call("PATCH", path, token=admin, body={"app": APP}).status == 200
    assert_error(call("PATCH", path, token=admin, body={"app": "other"}), 400, MSG["immutable"].format("app"))


def test_patch_needs_update_permission(v3, admin):
    identifier = created(admin, "treatments", treatment(date=now_ms() - 1_260_000))
    reply = call("PATCH", f"/api/v3/treatments/{identifier}", token=v3["careportal"]["token"], body={"notes": "x"})
    assert_error(reply, 403, "Missing permission api:treatments:update")


# ---- delete ----------------------------------------------------------------------------------------------------


def test_soft_delete_hides_from_read_search_and_writes(admin):
    """delete/operation.js markAsDeleted: isValid false; read 410; search leaves it out; PUT/PATCH 410."""
    doc = treatment(date=now_ms() - 1_320_000, notes="soft delete")
    identifier = created(admin, "treatments", doc)
    reply = call("DELETE", f"/api/v3/treatments/{identifier}", token=admin)
    assert reply.status == 200 and reply.body == {"status": 200}, reply
    assert_error(read(admin, "treatments", identifier), 410)
    assert identifier not in ids(search(admin, "treatments", notes="soft delete"))
    assert_error(call("PATCH", f"/api/v3/treatments/{identifier}", token=admin, body={"notes": "x"}), 410)
    assert_error(call("PUT", f"/api/v3/treatments/{identifier}", token=admin, body=doc), 410)


def test_permanent_delete_removes_the_document(admin):
    """delete/operation.js deletePermanently: permanent=true -> 200; then 404 and absent from history."""
    stamp = now_ms() - 5000
    identifier = created(admin, "treatments", treatment(date=now_ms() - 1_380_000))
    reply = call("DELETE", f"/api/v3/treatments/{identifier}", token=admin, params={"permanent": "true"})
    assert reply.status == 200, reply
    assert_error(read(admin, "treatments", identifier), 404)
    history = call("GET", f"/api/v3/treatments/history/{stamp}", token=admin)
    assert identifier not in [doc["identifier"] for doc in history.body["result"]]


def test_delete_missing_read_only_and_permission(v3, admin):
    assert_error(call("DELETE", "/api/v3/treatments/parity-missing", token=admin), 404)
    read_only = created(admin, "treatments", treatment(date=now_ms() - 1_440_000, readonly=True))
    assert_error(call("DELETE", f"/api/v3/treatments/{read_only}", token=admin), 422, MSG["readonly"])
    plain = created(admin, "treatments", treatment(date=now_ms() - 1_500_000))
    assert_error(call("DELETE", f"/api/v3/treatments/{plain}", token=v3["readable"]["token"]), 403,
                 "Missing permission api:treatments:delete")


# ---- search ----------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def search_set(v3):
    """Five treatments with distinct carbs and dates, eventType alternating, one deleted."""
    token = v3["admin"]["token"]
    base = now_ms() - 3 * 3_600_000
    made = []
    for index, carbs in enumerate((5, 10, 15, 20, 25)):
        made.append(created(token, "treatments", {
            "date": base + index * 60_000, "app": APP, "device": "parity-search",
            "eventType": "Meal Bolus" if index % 2 else "Snack Bolus", "carbs": carbs, "notes": f"search-{index}",
            "enteredBy": "parity-search"}))
    deleted = created(token, "treatments", {"date": base + 10 * 60_000, "app": APP, "device": "parity-search",
                                            "eventType": "Meal Bolus", "carbs": 30, "enteredBy": "parity-search"})
    assert call("DELETE", f"/api/v3/treatments/{deleted}", token=token).status == 200
    return {"ids": made, "base": base, "deleted": deleted}


@pytest.mark.parametrize(("params", "expected"), [
    ({"carbs$eq": "15"}, [2]),
    ({"carbs": "15"}, [2]),
    ({"carbs$ne": "15"}, [0, 1, 3, 4]),
    ({"carbs$gt": "15"}, [3, 4]),
    ({"carbs$gte": "15"}, [2, 3, 4]),
    ({"carbs$lt": "15"}, [0, 1]),
    ({"carbs$lte": "15"}, [0, 1, 2]),
    # storage/mongoCollection/utils.js:67-73 splits in/nin on '|' into STRINGS with no number conversion
    # (search/input.js parseValue only converts a whole numeric value), so on a numeric field $in matches
    # nothing (even one value) and $nin matches everything. Stock behaviour, pinned as served.
    ({"carbs$in": "5|25"}, []),
    ({"carbs$nin": "5|25"}, [0, 1, 2, 3, 4]),
    ({"carbs$in": "15"}, []),  # 15 parses to a number, then .toString().split gives ["15"]
    ({"eventType$in": "Meal Bolus|Other"}, [1, 3]),
    ({"eventType$nin": "Meal Bolus|Other"}, [0, 2, 4]),
    ({"carbs$eq": "'15'"}, []),
    ({"eventType$re": "^Meal"}, [1, 3]),
    ({"eventType": "Snack Bolus"}, [0, 2, 4]),
    ({"notes$re": "search-[34]"}, [3, 4]),
])
def test_search_filter_operators(admin, search_set, params, expected):
    """search/input.js:74-110 operators eq ne gt gte lt lte in nin re; deleted documents left out."""
    reply = search(admin, "treatments", enteredBy="parity-search", sort="date", **params)
    assert ids(reply) == [search_set["ids"][i] for i in expected]


def test_search_date_filter_formats_agree(admin, search_set):
    """search/input.js parseValue: date given as ISO, epoch ms or epoch s filters the same."""
    second = search_set["base"] + 60_000
    expected = search_set["ids"][1:]
    for value in (str(second), str(second // 1000), iso(datetime.fromtimestamp(second / 1000, UTC))):
        assert ids(search(admin, "treatments", enteredBy="parity-search", sort="date",
                          **{"date$gte": value})) == expected, value


def test_search_unsupported_operator(admin):
    assert_error(search(admin, "treatments", **{"carbs$foo": "1"}), 400, MSG["operator"].format("foo"))


def test_search_sort_and_sort_desc(admin, search_set):
    """search/input.js parseSort."""
    assert ids(search(admin, "treatments", enteredBy="parity-search", sort="carbs")) == search_set["ids"]
    assert ids(search(admin, "treatments", enteredBy="parity-search", **{"sort$desc": "carbs"})) == \
        search_set["ids"][::-1]
    assert_error(search(admin, "treatments", sort="carbs", **{"sort$desc": "carbs"}), 400, MSG["sort"])


@pytest.mark.parametrize(("limit", "ok"), [("2", True), ("1000", True), ("0", False), ("1001", False),
                                           ("abc", False), ("-1", False), ("1.5", False)])
def test_search_limit_bounds(admin, search_set, limit, ok):
    """collection.js parseLimit: whole number 1..API3_MAX_LIMIT (1000)."""
    reply = search(admin, "treatments", enteredBy="parity-search", sort="date", limit=limit)
    if ok:
        assert ids(reply) == search_set["ids"][:min(int(limit), 5)]
    else:
        assert_error(reply, 400, MSG["limit"])


@pytest.mark.parametrize(("skip", "ok"), [("0", True), ("2", True), ("-1", False), ("abc", False)])
def test_search_skip(admin, search_set, skip, ok):
    """search/input.js parseSkip."""
    reply = search(admin, "treatments", enteredBy="parity-search", sort="date", skip=skip)
    if ok:
        assert ids(reply) == search_set["ids"][int(skip):]
    else:
        assert_error(reply, 400, MSG["skip"])


def test_search_fields_projection(admin, search_set):
    reply = search(admin, "treatments", enteredBy="parity-search", sort="date", fields="carbs")
    assert reply.status == 200 and reply.body["result"] == [{"carbs": c} for c in (5, 10, 15, 20, 25)]


def test_search_paging_is_a_total_order_with_ties(stock, admin):
    """search/input.js:186-192 (15.0.9): _id breaks ties, so pages never repeat or skip documents. Documents
    without identifier and with equal created_at/date, as bulk v1 imports leave them."""
    when = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=5)
    rows = [{"_id": uuid.uuid4().hex[:24], "eventType": "Note", "created_at": iso(when), "date": millis(when),
             "enteredBy": "parity-ties", "notes": f"tie-{i}"} for i in range(12)]
    as_object_ids = ".map(x => Object.assign(x, {_id: ObjectId(x._id)}))"
    stock.mongo("db.treatments.insertMany(" + json.dumps(rows) + as_object_ids + ");")
    seen = []
    for skip in range(0, 12, 3):
        reply = search(admin, "treatments", enteredBy="parity-ties", limit="3", skip=str(skip))
        assert reply.status == 200, reply
        seen.extend(doc["notes"] for doc in reply.body["result"])
    assert sorted(seen) == sorted(row["notes"] for row in rows), f"pages repeated or skipped documents: {seen}"


def test_settings_need_admin(v3):
    """search/operation.js:12-16 and history/operation.js: settings need api:settings:admin."""
    assert_error(search(v3["readable"]["token"], "settings"), 403, "Missing permission api:settings:admin")
    assert_error(call("GET", "/api/v3/settings/history/0", token=v3["readable"]["token"]), 403,
                 "Missing permission api:settings:admin")
    assert search(v3["admin"]["token"], "settings").status == 200


def test_search_output_format_by_extension(admin, search_set):
    """renderer.js extension2accept: .csv and .xml map to Accept; an unknown extension is 406."""
    for extension, media in (("json", "application/json"), ("csv", "text/csv"), ("xml", "application/xml")):
        reply = call("GET", f"/api/v3/treatments.{extension}", token=admin,
                     params={"enteredBy": "parity-search"}, headers={"Accept": "*/*"})
        assert reply.status == 200 and reply.headers["content-type"].startswith(media), (extension, reply)
    assert_error(call("GET", "/api/v3/treatments.nosuchext", token=admin), 406, MSG["format"])


# ---- history ---------------------------------------------------------------------------------------------------


def test_history_requires_last_modified(admin):
    """history/operation.js parseFilter."""
    assert_error(call("GET", "/api/v3/treatments/history", token=admin), 400, MSG["last_modified"])
    assert_error(call("GET", "/api/v3/treatments/history/not-a-date", token=admin), 400, MSG["last_modified"])


def test_history_returns_changes_after_a_time_in_order_including_deletions(admin):
    """history/operation.js: srvModified > path value (or >= header), ascending; deleted included with
    isValid false; Last-Modified and ETag W/"<max srvModified>"."""
    start = now_ms()
    first = created(admin, "treatments", treatment(date=now_ms() - 1_560_000, notes="history-1"))
    second = created(admin, "treatments", treatment(date=now_ms() - 1_620_000, notes="history-2"))
    assert call("DELETE", f"/api/v3/treatments/{first}", token=admin).status == 200
    reply = call("GET", f"/api/v3/treatments/history/{start - 1}", token=admin)
    assert reply.status == 200, reply
    rows = [doc for doc in reply.body["result"] if doc["identifier"] in (first, second)]
    assert [doc["identifier"] for doc in rows] == [second, first]
    assert rows[1]["isValid"] is False
    stamps = [doc["srvModified"] for doc in reply.body["result"]]
    assert stamps == sorted(stamps)
    assert reply.headers["etag"] == f'W/"{max(stamps)}"'
    assert reply.headers["last-modified"] == http_date(max(stamps))
    by_header = call("GET", "/api/v3/treatments/history", token=admin,
                     headers={"Last-Modified": http_date(start - 1000)})
    assert {first, second} <= {doc["identifier"] for doc in by_header.body["result"]}


def test_history_limit(admin):
    start = now_ms()
    for index in range(3):
        created(admin, "treatments", treatment(date=now_ms() - 1_700_000 - index * 1000, notes=f"hl-{index}"))
    reply = call("GET", f"/api/v3/treatments/history/{start - 1}", token=admin, params={"limit": "2"})
    assert reply.status == 200 and len(reply.body["result"]) == 2, reply
    assert_error(call("GET", f"/api/v3/treatments/history/{start}", token=admin, params={"limit": "0"}), 400,
                 MSG["limit"])


# ---- v3 and v1 see the same documents ---------------------------------------------------------------------------


def test_v3_created_treatment_is_served_by_v1(admin, v3):
    """A v3 create is visible to v1 with the same values (the integration reads treatments through v1)."""
    when = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
    identifier = created(admin, "treatments", treatment(date=millis(when), notes="v3-to-v1", carbs=9))
    status, _, rows = request("/api/v1/treatments.json", headers={"Authorization": f"Bearer {v3['readable']['token']}"},
                              params={"find[notes]": "v3-to-v1"})
    assert status == 200 and len(rows) == 1, rows
    row = rows[0]
    assert (row["identifier"], row["insulin"], row["carbs"], row["eventType"]) == (identifier, 1.5, 9,
                                                                                 "Correction Bolus")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", row["created_at"])
    assert parsedate_to_datetime(http_date(millis(when))) == when


# ---- v1 records through v3 ----------------------------------------------------------------------------------


def test_v1_record_is_addressed_by_its_id(stock, admin):
    """storage/mongoCollection/utils.js normalizeDoc: a record without identifier is served with
    identifier = _id; find.js findOne/filterForOne addresses it by that _id."""
    when = datetime.fromtimestamp((now_ms() - 1_800_000) // 1000, UTC)
    old = v1_upload(stock, "treatments", {"created_at": iso(when), "eventType": "Note", "notes": "v1-by-id",
                                          "enteredBy": "parity"})
    doc = read(admin, "treatments", old["_id"]).body["result"]
    assert doc["identifier"] == old["_id"] and "_id" not in doc and doc["notes"] == "v1-by-id"
    assert ids(search(admin, "treatments", notes="v1-by-id")) == [old["_id"]]


def test_devicestatus_deduplicates_on_created_at_and_device(stock, admin):
    """setup.js devicestatus dedupFallbackFields created_at + device; v1 stores utcOffset (devicestatus.js:112)."""
    when = datetime.fromtimestamp((now_ms() - 1_860_000) // 1000, UTC)
    old = v1_upload(stock, "devicestatus", {"device": "parity-dedup-loop", "uploaderBattery": 50,
                                            "created_at": iso(when)})
    reply = create(admin, "devicestatus", {"date": millis(when), "app": APP, "device": "parity-dedup-loop",
                                           "identifier": "parity-dedup-devicestatus"})
    assert reply.status == 200, reply
    assert reply.body["deduplicatedIdentifier"] == old["_id"] and reply.body["isDeduplication"] is True


def test_profile_matching_a_v1_profile_is_rejected_on_utc_offset(stock, admin):
    """setup.js profile dedupFallbackFields created_at matches the v1 record, but v1 profile.js stores no
    utcOffset while v3 collection.js parseDate always adds one, and update/validate.js isSameAsStored has no
    allowance for utcOffset: 400 'Field utcOffset cannot be modified by the client'. Stock behaviour."""
    when = datetime.fromtimestamp((now_ms() - 1_870_000) // 1000, UTC)
    old = v1_upload(stock, "profile", {"defaultProfile": "Parity", "store": {}, "created_at": iso(when)})
    assert "utcOffset" not in read(admin, "profile", old["_id"]).body["result"]
    reply = create(admin, "profile", {"date": millis(when), "app": APP, "identifier": "parity-dedup-profile"})
    assert_error(reply, 400, MSG["immutable"].format("utcOffset"))


def test_food_from_v1_never_matches_by_created_at(stock, admin):
    """v1 food.js:51 overwrites created_at with the server clock, so a v3 create with the uploaded time does
    not meet the created_at fallback: 201, a second document."""
    when = datetime.fromtimestamp((now_ms() - 3 * 86_400_000) // 1000, UTC)
    v1_upload(stock, "food", {"name": "parity food", "carbs": 10, "created_at": iso(when)})
    stored = search(admin, "food", name="parity food").body["result"]
    assert len(stored) == 1 and stored[0]["created_at"] != iso(when)
    reply = create(admin, "food", {"date": millis(when), "app": APP, "name": "parity food v3"})
    assert reply.status == 201, reply


# ---- write purification ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("collection", "purified"), [("treatments", True), ("entries", True),
                                                      ("devicestatus", True), ("settings", False)])
def test_writes_strip_script_markup_except_settings(admin, collection, purified):
    """shared/writePurifier.js PURIFIED_COLLECTIONS (devicestatus, entries, food, profile, treatments) and
    server/purifier.js: sanitize-html with disallowedTagsMode 'discard' ('<script>..</script>safe' -> 'safe');
    text with no tag start is kept byte for byte; settings are not purified."""
    hostile, plain = "<script>alert(1)</script>safe", "a < b && c > d"
    when = now_ms() - 1_920_000 - len(collection) * 1000
    doc = {"date": when, "app": APP, "device": f"parity-purify-{collection}", "notes": hostile, "plain": plain}
    if collection == "entries":
        doc.update(type="sgv", sgv=120)
    stored = read(admin, collection, created(admin, collection, doc)).body["result"]
    assert stored["notes"] == ("safe" if purified else hostile)
    assert stored["plain"] == plain


def test_purifier_scrubs_nested_strings(admin):
    """server/purifier.js purifyObject walks nested objects and arrays."""
    doc = treatment(date=now_ms() - 1_980_000, extra={"list": ["<script>x</script>kept", {"deep": "<b>b</b>"}]})
    stored = read(admin, "treatments", created(admin, "treatments", doc)).body["result"]
    assert stored["extra"] == {"list": ["kept", {"deep": "<b>b</b>"}]}


# ---- limits, history boundaries, delete repeats -----------------------------------------------------------------


@pytest.mark.parametrize("limit", ["0x10", "1e2", "+5", "5.0"])
def test_limit_accepts_plain_digits_only(admin, limit):
    """generic/collection.js parseLimit: /^\\s*\\d+\\s*$/, so hex, exponent, sign and decimal forms are 400."""
    assert_error(search(admin, "treatments", limit=limit), 400, MSG["limit"])


def test_default_limit_is_the_max_limit(stock, admin):
    """collection.js parseLimit: no limit -> API3_MAX_LIMIT (unset here) or const.json API3_MAX_LIMIT 1000."""
    when = datetime.now(UTC).replace(microsecond=0) - timedelta(days=2)
    stock.mongo("db.treatments.insertMany(Array.from({length: 1005}, (_, i) => ({eventType: 'Note', "
                f"created_at: '{iso(when)}', enteredBy: 'parity-bulk', notes: 'bulk-' + i}})));")
    assert len(ids(search(admin, "treatments", enteredBy="parity-bulk"))) == 1000
    assert len(ids(search(admin, "treatments", enteredBy="parity-bulk", limit="1000"))) == 1000
    assert_error(search(admin, "treatments", enteredBy="parity-bulk", limit="1001"), 400, MSG["limit"])
    stock.mongo("db.treatments.deleteMany({enteredBy: 'parity-bulk'});")


def test_history_path_is_exclusive_and_header_is_inclusive_to_the_second(admin):
    """history/operation.js parseFilter: the path timestamp uses gt; the Last-Modified header is floored to the
    second (dateTools.floorSeconds) and uses gte."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 2_040_000, notes="history-edge"))
    stamp = read(admin, "treatments", identifier).body["result"]["srvModified"]
    at = {doc["identifier"] for doc in call("GET", f"/api/v3/treatments/history/{stamp}", token=admin).body["result"]}
    before = call("GET", f"/api/v3/treatments/history/{stamp - 1}", token=admin).body["result"]
    assert identifier not in at
    assert identifier in {doc["identifier"] for doc in before}
    header = call("GET", "/api/v3/treatments/history", token=admin, headers={"Last-Modified": http_date(stamp)})
    assert identifier in {doc["identifier"] for doc in header.body["result"]}


def test_history_with_nothing_new_is_an_empty_200_without_etag(admin):
    """history/operation.js: no rows -> 200 [] and no Last-Modified/ETag headers."""
    reply = call("GET", f"/api/v3/treatments/history/{now_ms() + 86_400_000}", token=admin)
    assert reply.status == 200 and reply.body == {"status": 200, "result": []}, reply
    assert "etag" not in reply.headers and "last-modified" not in reply.headers


def test_delete_repeats_and_then_purges(v3, admin):
    """delete/operation.js: findOne does not filter isValid, so deleting a soft-deleted document again is 200
    (modifiedBy and srvModified move on); permanent=true then removes it; a further delete is 404."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 2_100_000))
    path = f"/api/v3/treatments/{identifier}"
    assert call("DELETE", path, token=admin).status == 200
    first = call("GET", f"/api/v3/treatments/history/{now_ms() - 60_000}", token=admin).body["result"]
    stamp = next(doc["srvModified"] for doc in first if doc["identifier"] == identifier)
    assert call("DELETE", path, token=admin).status == 200
    again = call("GET", f"/api/v3/treatments/history/{stamp}", token=admin).body["result"]
    row = next(doc for doc in again if doc["identifier"] == identifier)
    assert row["isValid"] is False and row["modifiedBy"] == v3["admin"]["name"]
    assert call("DELETE", path, token=admin, params={"permanent": "true"}).status == 200
    assert_error(call("DELETE", path, token=admin), 404)
    assert_error(call("DELETE", path, token=admin, params={"permanent": "true"}), 404)


def test_permanent_needs_the_exact_string_true(admin):
    """delete/operation.js: only permanent === "true" deletes for good; any other value is a soft delete."""
    identifier = created(admin, "treatments", treatment(date=now_ms() - 2_160_000))
    assert call("DELETE", f"/api/v3/treatments/{identifier}", token=admin, params={"permanent": "1"}).status == 200
    assert_error(read(admin, "treatments", identifier), 410)
