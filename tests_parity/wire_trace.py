"""Validate actual Home Assistant HTTP exchanges without reporting their credentials."""

from hashlib import sha1

from .stock_contract import ContractViolation, PublishedResponseDifference


ROUTES = {
    "/api/v1/status.json": "v1.status",
    "/api/v1/entries.json": "v1.entries",
    "/api/v1/treatments.json": "v1.treatments",
    "/api/v1/devicestatus": "v1.devicestatus",
    "/api/v2/properties/bgnow": "v2.bgnow",
    "/api/v2/properties/iage,cage,sage,bage": "v2.ages",
    "/api/v2/properties/pump": "v2.pump",
    "/api/v2/properties/bgnow,delta,direction,iob,cob,ar2,basal": "v2.properties",
    "/api/v3/version": "v3.version",
    "/api/v3/entries": "v3.entries",
    "/api/v3/treatments": "v3.treatments",
    "/api/v3/devicestatus": "v3.devicestatus",
    "/api/v3/lastModified": "v3.last_modified",
}
EXCHANGE = "/api/v2/authorization/request/"
HISTORY = "/api/v3/entries/history/"
V3_PROTECTED = {"v3.entries", "v3.treatments", "v3.devicestatus", "v3.last_modified", "v3.history"}
WATCHED_HEADERS = {"api-secret", "authorization", "if-modified-since", "last-modified"}


class HAReadEvidence:
    """Check each wire request and response and retain only fixed route and evidence labels."""

    def __init__(self, contract, subject):
        self.contract = contract
        self._subject = subject
        self._digest = sha1(subject.encode()).hexdigest()
        self._bearers = set()
        self.routes = set()
        self.failures = set()
        self.schema_differences = set()

    def _route(self, path):
        if path == EXCHANGE + self._subject:
            return "v2.exchange", EXCHANGE + "<subject>"
        if path.startswith(HISTORY):
            return "v3.history", path
        return ROUTES.get(path.rstrip("/"), "unexpected"), path

    def _auth(self, headers, params):
        transports = {
            name for name, present in (
                ("subject_digest", "api-secret" in headers),
                ("subject_query", "token" in params),
                ("bearer", "authorization" in headers),
            ) if present
        }
        if not transports:
            return "none"
        if transports == {"subject_digest"} and headers["api-secret"] == self._digest:
            return "subject_digest"
        if transports == {"subject_query"} and params["token"] == self._subject:
            return "subject_query"
        if transports == {"bearer"} and headers["authorization"] in self._bearers:
            return "bearer"
        return "unexpected"

    def record(self, method, path, headers, status, content_type, body, *, query):
        route, contract_path = self._route(path)
        relevant_headers = [(name.lower(), value) for name, value in headers.items() if name.lower() in WATCHED_HEADERS]
        headers = dict(relevant_headers)
        params = dict(query)
        auth = self._auth(headers, params)
        evidence = "rejected"
        try:
            if route == "unexpected":
                raise ContractViolation("unsupported path")
            if len(params) != len(query):
                raise ContractViolation("duplicate query parameter")
            if len(headers) != len(relevant_headers) or auth == "unexpected":
                raise ContractViolation("unexpected authentication")
            if "token" in params:
                params["token"] = "<present>"
            evidence = self.contract.validate_exchange(
                method, contract_path, status=status, content_type=content_type, body=body,
                params=params, headers=headers,
            )
        except ContractViolation as exc:
            # The contract reports fixed rule names and schema pointers without input values.
            self.failures.add((route, str(exc)))
        except PublishedResponseDifference as exc:
            evidence = "schema-difference"
            self.schema_differences.update((route, detail) for detail in exc.diagnostics)
        else:
            evidence = "stock-source" if evidence == "source-v2" else "schema"
            if route == "v2.exchange" and status == 200:
                # Only a bearer minted for this subject on this stock site is accepted.
                self._bearers.add(f"Bearer {body['token']}")
        self.routes.add((route, status, auth, evidence))

    def trace_config(self, origin):
        from aiohttp import ClientError, TraceConfig

        async def started(_session, _context, params):
            if str(params.url.origin()) != origin or params.method != "GET":
                self.failures.add(("unexpected", "non-stock or mutating request"))
                raise RuntimeError("HA issued a non-stock or mutating request")

        async def ended(_session, _context, params):
            response = params.response
            try:
                # aiohttp caches the bytes, so the real product can read the same body.
                body = await response.json(content_type=None)
            except (ClientError, ValueError):
                self.failures.add((self._route(params.url.path)[0], "response body is unreadable JSON"))
                return
            self.record(
                params.method, params.url.path, params.headers, response.status,
                response.headers.get("Content-Type", ""), body, query=list(params.url.query.items()),
            )

        async def redirected(_session, _context, params):
            self.failures.add((self._route(params.url.path)[0], "stock request redirected"))
            raise RuntimeError("HA stock request redirected")

        trace = TraceConfig()
        trace.on_request_start.append(started)
        trace.on_request_end.append(ended)
        trace.on_request_redirect.append(redirected)
        trace.freeze()
        return trace
