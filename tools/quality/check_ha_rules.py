"""Check the fork's inventory and its local Home Assistant release readiness.

Run with Python 3.12+. Inventory mode checks the offline canonical pin, evidence
references and implemented source verifiers. Readiness additionally requires all
manual work and applicability decisions to be discharged. A local result does
not constitute a Home Assistant tier award.

For a manual rule, generate scope with --review-scope RULE before changing its
status. Give the current evidence, scope and any necessary test results to a
qualified reviewer through a protected fork PR. Record the review's GitHub
author as reviewer, its permalink as url, and its specific rule conclusion as
rationale in the chosen scope object. Add it to the rule as "review", with the
matching "reviewed" or "exempt" status. The fork owner must approve exemptions
in a linked review or comment; each must match a published exception. The
protected PR reviewer verifies the linked decision, author and scope. This
offline checker verifies that record's form and source binding, without access
to authenticate GitHub users, branch protection or the decision's contents.

The three measured rules cover full config-flow coverage, integration coverage,
and strict typing. They remain unverified in offline readiness. The release
workflow passes --validate-sha for a clean checkout of the tag's commit. The
checker verifies the workflow's enforceable topology and the successful GitHub
Actions Validate attempt for that exact commit through the native workflow gate.

When updating the pin, compare a reviewed copy of the official hassfest source
using --upstream-source. Also verify the published contributor index. Normal CI
does not fetch from the network or implicitly adopt changed rules.
"""

import argparse
import ast
from collections import Counter
from functools import cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = "custom_components/nightscout_extended"
INVENTORY = "docs/quality/ha-rules.json"
CANONICAL = "docs/quality/ha-official-rules.json"
# SHA-256 of the canonical projection encoded as compact, sorted-key JSON.
PIN_SHA256 = "aba98a3315afc7e5f65dc3cab61298d9e8057ce858650090980ee0f82cff4a7c"
TIERS = ("bronze", "silver", "gold", "platinum")
RULE_FIELDS = {"id", "tier", "status", "requirement", "evidence"}
RULE_ID = re.compile(r"[a-z]+(?:-[a-z]+)*")
STATUSES = ("automated", "manual", "measured", "open")
DECISIONS = ("reviewed", "exempt")
MEASURED_RULES = {"config-flow-test-coverage", "test-coverage", "strict-typing"}
# Published exceptions applicable to a potential single-site cloud integration.
# See the Exceptions section at the contributor rule URL for each identifier.
EXEMPTIBLE_RULES = {
    "docs-conditions", "docs-triggers", "discovery", "discovery-update-info", "dynamic-devices", "stale-devices",
}
REVIEW_SOURCES = {".py", ".json", ".yaml", ".yml", ".js"}
REVIEW_FIELDS = {"rule", "decision", "pin", "mapping_sha256", "source_sha256", "reviewer", "url", "rationale"}
FORK_REVIEW = re.compile(
    r"https://github\.com/Jackson-Devices/ha-nightscout-extended/pull/[1-9]\d*#(pullrequestreview|issuecomment)-[1-9]\d*"
)
GITHUB_LOGIN = re.compile(r"[a-zA-Z\d](?:[a-zA-Z\d-]{0,37}[a-zA-Z\d])?")


class InvalidInventory(ValueError):
    """A malformed inventory or evidence check that could not establish its claim."""


def distinct_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInventory(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


@cache
def source_text(root, path):
    """Read a checked-out, repository-relative path."""
    relative = PurePosixPath(path)
    if relative.is_absolute() or relative.as_posix() != path or set(relative.parts) & {"..", ".git"}:
        raise InvalidInventory(f"invalid repository-relative evidence path: {path}")
    if "\\" in path or ":" in path:
        raise InvalidInventory(f"invalid repository-relative evidence path: {path}")
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise InvalidInventory(f"missing or out-of-tree evidence file: {path}")
    return target.read_text(encoding="utf-8")


def load_canonical(root):
    canonical = json.loads(source_text(root, CANONICAL), object_pairs_hook=distinct_keys)
    if json_digest(canonical) != PIN_SHA256:
        raise InvalidInventory("canonical pin differs from the reviewed Home Assistant Core projection")
    expected = {rule: tier for tier in TIERS for rule in canonical["tiers"][tier]}
    return canonical, expected


def load_upstream_rules(path):
    """Read the official source's ALL_RULES declaration without importing it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    declarations = [
        node.value for node in tree.body
        if isinstance(node, ast.Assign) and any(ast.unparse(target) == "ALL_RULES" for target in node.targets)
    ]
    if len(declarations) != 1 or not isinstance(declarations[0], ast.List):
        raise InvalidInventory("expected one hassfest ALL_RULES list")
    rules = {}
    for rule in declarations[0].elts:
        if not isinstance(rule, ast.Call) or ast.unparse(rule.func) != "Rule" or len(rule.args) < 2:
            raise InvalidInventory("unrecognized entry in hassfest ALL_RULES")
        entry, tier = rule.args[:2]
        if not (
            isinstance(entry, ast.Constant) and isinstance(entry.value, str) and RULE_ID.fullmatch(entry.value)
            and isinstance(tier, ast.Attribute) and ast.unparse(tier.value) == "ScaledQualityScaleTiers"
            and tier.attr.lower() in TIERS
        ):
            raise InvalidInventory("unrecognized rule identifier or tier in hassfest ALL_RULES")
        if entry.value in rules:
            raise InvalidInventory(f"duplicate upstream rule: {entry.value}")
        rules[entry.value] = tier.attr.lower()
    return rules


def assert_rules_match(actual, expected):
    missing = sorted(expected.keys() - actual.keys())
    unknown = sorted(actual.keys() - expected.keys())
    incorrect_tiers = [
        f"{rule} ({actual[rule]!r}, expected {expected[rule]!r})"
        for rule in sorted(expected.keys() & actual.keys()) if expected[rule] != actual[rule]
    ]
    failures = []
    if missing:
        failures.append("missing official rules: " + ", ".join(missing))
    if unknown:
        failures.append("unknown official rules: " + ", ".join(unknown))
    if incorrect_tiers:
        failures.append("wrong tier: " + ", ".join(incorrect_tiers))
    if failures:
        raise InvalidInventory("; ".join(failures))


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def json_digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def validate_evidence(root, rule):
    refs = rule["evidence"]
    if not isinstance(refs, list) or not refs:
        raise InvalidInventory(f"{rule['id']}: evidence must contain at least one exact source reference")
    seen = set()
    for ref in refs:
        if not isinstance(ref, dict) or ref.keys() != {"path", "anchor"} or not all(map(is_text, ref.values())):
            raise InvalidInventory(f"{rule['id']}: evidence entries require a path and a literal source anchor")
        key = (ref["path"], ref["anchor"])
        if key in seen:
            raise InvalidInventory(f"{rule['id']}: duplicate evidence reference")
        seen.add(key)
        if ref["anchor"] not in source_text(root, ref["path"]):
            raise InvalidInventory(f"{rule['id']}: missing evidence anchor in {ref['path']}")
    return {path for path, _ in seen}


def review_scope(root, rule, status, evidence_paths):
    mapping = {key: rule[key] for key in RULE_FIELDS - {"status"}}
    sources = set(evidence_paths)
    if status == "exempt":
        # Applicability can change when a newly introduced platform registers features.
        sources.update(
            path.relative_to(root).as_posix()
            for path in (root / INTEGRATION).rglob("*")
            if path.is_file() and path.suffix in REVIEW_SOURCES
        )
    return {
        "rule": rule["id"],
        "decision": status,
        "pin": PIN_SHA256,
        "mapping_sha256": json_digest(mapping),
        "source_sha256": {
            path: hashlib.sha256(source_text(root, path).encode()).hexdigest() for path in sorted(sources)
        },
    }


def validate_review(root, rule, evidence_paths):
    name, status, review = rule["id"], rule["status"], rule["review"]
    if name in MEASURED_RULES or name in VERIFIERS:
        raise InvalidInventory(f"{name}: requires executable proof")
    if status == "exempt" and name not in EXEMPTIBLE_RULES:
        raise InvalidInventory(f"{name}: no supported published exemption")
    if not isinstance(review, dict) or review.keys() != REVIEW_FIELDS:
        raise InvalidInventory(f"{name}: invalid review fields")
    url = FORK_REVIEW.fullmatch(review["url"]) if isinstance(review["url"], str) else None
    if not url or (status == "reviewed" and url.group(1) != "pullrequestreview"):
        raise InvalidInventory(f"{name}: review URL must point to the fork's pull request review or owner decision")
    if not isinstance(review["reviewer"], str) or not GITHUB_LOGIN.fullmatch(review["reviewer"]):
        raise InvalidInventory(f"{name}: specify the GitHub review author")
    rationale = review["rationale"]
    if not is_text(rationale) or rationale.strip() == rule["requirement"].strip():
        raise InvalidInventory(f"{name}: provide the reviewer's specific rationale")

    scope = review_scope(root, rule, status, evidence_paths)
    if review["rule"] != scope["rule"]:
        raise InvalidInventory(f"{name}: review rule does not match its inventory entry")
    if review["decision"] != scope["decision"]:
        raise InvalidInventory(f"{name}: review decision does not match its inventory status")
    if review["pin"] != scope["pin"]:
        raise InvalidInventory(f"{name}: review canonical pin is stale")
    if review["mapping_sha256"] != scope["mapping_sha256"]:
        raise InvalidInventory(f"{name}: review mapping does not match current references and requirement")
    if review["source_sha256"] != scope["source_sha256"]:
        raise InvalidInventory(f"{name}: stale or incomplete source digest in review")


def load_inventory(root, expected):
    data = json.loads(source_text(root, INVENTORY), object_pairs_hook=distinct_keys)
    if (
        not isinstance(data, dict) or data.keys() != {"schema", "scope", "policy", "rules"}
        or type(data["schema"]) is not int or data["schema"] != 1 or not isinstance(data["rules"], list)
        or not is_text(data["scope"]) or not is_text(data["policy"])
    ):
        raise InvalidInventory("invalid quality inventory schema")

    inventory = {}
    for rule in data["rules"]:
        if not isinstance(rule, dict) or not is_text(rule.get("id")):
            raise InvalidInventory("each rule must have an identifier")
        name = rule["id"]
        if name in inventory:
            raise InvalidInventory(f"duplicate rule: {name}")
        inventory[name] = rule
        status = rule.get("status")
        fields = RULE_FIELDS | {"review"} if status in DECISIONS else RULE_FIELDS
        if (
            rule.keys() != fields or status not in STATUSES + DECISIONS
            or not all(is_text(rule[field]) for field in ("tier", "status", "requirement"))
        ):
            raise InvalidInventory(f"{name}: invalid rule fields or status")
        if name in MEASURED_RULES and status != "measured":
            raise InvalidInventory(f"{name}: requires executable proof through measured status")
        if status == "measured" and name not in MEASURED_RULES:
            raise InvalidInventory(f"{name}: no supported measured verifier")

    assert_rules_match({name: rule["tier"] for name, rule in inventory.items()}, expected)
    return inventory


def calls(node, names):
    return [call for call in ast.walk(node) if isinstance(call, ast.Call) and ast.unparse(call.func) in names]


def async_function(tree, name):
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise InvalidInventory(f"expected async function {name}")


def assignment(node, target, value):
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and ast.unparse(node.targets[0]) == target
        and ast.unparse(node.value) == value
    )


def verify_action_setup(root, modules):
    module = modules["__init__.py"]
    setup = async_function(module, "async_setup")
    registrations = [
        call for tree in modules.values()
        for call in calls(tree, {"hass.services.async_register", "self.hass.services.async_register"})
    ]
    direct_registration = {statement.value for statement in setup.body if isinstance(statement, ast.Expr)}
    actual = [
        [ast.unparse(arg) for arg in call.args[:3]]
        for call in registrations if call in direct_registration
    ]
    declared = re.findall(r"^([a-z][a-z_0-9]*):[ \t]*$", source_text(root, f"{INTEGRATION}/services.yaml"), re.M)
    if (
        len(registrations) != 1
        or actual != [["DOMAIN", "SERVICE_GET_GLUCOSE_HISTORY", "get_glucose_history"]]
        or declared != ["get_glucose_history"]
        or not any(
            assignment(node, "SERVICE_GET_GLUCOSE_HISTORY", "'get_glucose_history'")
            for node in modules["const.py"].body
        )
        or not calls(async_function(setup, "get_glucose_history"), {"_async_get_glucose_history"})
    ):
        raise InvalidInventory("declared glucose history action must be registered once, directly in async_setup")


def verify_runtime_data(_root, modules):
    setup = async_function(modules["__init__.py"], "async_setup_entry")
    steps = [ast.unparse(statement) for statement in setup.body]
    writer = "entry.runtime_data = coordinator"
    forward = "await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)"
    typed_alias = ast.parse("type NightscoutConfigEntry = ConfigEntry[NightscoutCoordinator]").body[0]
    readers = {
        "sensor.py": "async_setup_entry",
        "calendar.py": "async_setup_entry",
        "diagnostics.py": "async_get_config_entry_diagnostics",
    }
    if (
        writer not in steps or forward not in steps or steps.index(writer) > steps.index(forward)
        or not any(
            ast.dump(node) == ast.dump(typed_alias) for node in modules["coordinator.py"].body
        )
        or any(
            not any(
                isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and ast.unparse(node) == "entry.runtime_data"
                for node in ast.walk(async_function(modules[file], function))
            )
            for file, function in readers.items()
        )
    ):
        raise InvalidInventory(
            "expected typed entry.runtime_data to be set before platform setup and read by consumers"
        )


def verify_injected_session(_root, modules):
    clients = {}
    for file, tree in modules.items():
        if calls(tree, {"ClientSession", "aiohttp.ClientSession"}):
            raise InvalidInventory(f"{file} creates its own ClientSession")
        if constructors := calls(tree, {"NightscoutClient"}):
            clients[file] = [
                ast.unparse(construct.args[0]) if construct.args else ""
                for construct in constructors
            ]
    if clients != {
        "__init__.py": ["async_get_clientsession(hass)"],
        "config_flow.py": ["async_get_clientsession(self.hass)"],
    } or any(
        not any(
            isinstance(node, ast.ImportFrom)
            and node.module == "homeassistant.helpers.aiohttp_client"
            and node.level == 0
            and any(alias.name == "async_get_clientsession" and alias.asname is None for alias in node.names)
            for node in modules[file].body
        )
        for file in clients
    ):
        raise InvalidInventory("both setup and config flow must inject Home Assistant's HTTP session")
    api = modules["api.py"]
    client = next(
        (node for node in api.body if isinstance(node, ast.ClassDef) and node.name == "NightscoutClient"),
        None,
    )
    if client is None:
        raise InvalidInventory("missing NightscoutClient")
    constructor = next(
        (node for node in client.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"),
        None,
    )
    request = async_function(client, "_request")
    if (
        constructor is None or len(constructor.args.args) < 2 or constructor.args.args[1].arg != "session"
        or not any(assignment(node, "self._session", "session") for node in constructor.body)
        or not any(
            isinstance(node, ast.AsyncWith) and any(
                isinstance(item.context_expr, ast.Call) and ast.unparse(item.context_expr.func) == "self._session.get"
                for item in node.items
            )
            for node in ast.walk(request)
        )
    ):
        raise InvalidInventory("the async transport must retain and use the injected session")


VERIFIERS = {
    "action-setup": (verify_action_setup, ("__init__.py", "const.py", "services.yaml")),
    "runtime-data": (
        verify_runtime_data,
        ("__init__.py", "calendar.py", "coordinator.py", "diagnostics.py", "sensor.py"),
    ),
    "inject-websession": (verify_injected_session, ("__init__.py", "api.py", "config_flow.py")),
}


def validate_proofs(root, inventory):
    modules = {
        path.relative_to(root / INTEGRATION).as_posix(): ast.parse(source_text(root, path.relative_to(root).as_posix()))
        for path in sorted((root / INTEGRATION).rglob("*.py"))
    }
    for name, rule in inventory.items():
        evidence_paths = validate_evidence(root, rule)
        if rule["status"] in DECISIONS:
            validate_review(root, rule, evidence_paths)
            continue
        if rule["status"] != "automated":
            continue
        if name not in VERIFIERS:
            raise InvalidInventory(f"{name}: no implemented verifier")
        verifier, required = VERIFIERS[name]
        if not all(f"{INTEGRATION}/{file}" in evidence_paths for file in required):
            raise InvalidInventory(f"{name}: evidence does not name every source required by its verifier")
        try:
            verifier(root, modules)
        except (InvalidInventory, KeyError) as error:
            raise InvalidInventory(f"{name}: {error}") from error


def confirm_validate(root, sha):
    """Verify the checked-out commit and require live, source-bound Validate proof."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise InvalidInventory("Validate proof needs a full lowercase commit SHA")
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=root, capture_output=True, text=True, check=False,
    )
    if head.returncode or head.stdout.strip() != sha:
        raise InvalidInventory("Validate proof SHA does not match the checkout commit")
    status = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=root, capture_output=True, text=True, check=False,
    )
    if status.returncode or status.stdout.strip():
        raise InvalidInventory("Validate proof requires a clean checkout of the release commit")
    gate = [sys.executable, "-B", ".github/scripts/check_workflow_gates.py"]
    if subprocess.run(gate, cwd=root, check=False).returncode:
        raise InvalidInventory("Validate workflow enforcement did not pass verification")
    if subprocess.run([*gate, "--release-sha", sha], cwd=root, check=False).returncode:
        raise InvalidInventory("missing trusted successful Validate evidence for the release commit")


def report(inventory, measured_verified):
    for tier in TIERS:
        rows = [rule for rule in inventory.values() if rule["tier"] == tier]
        counts = Counter(rule["status"] for rule in rows)
        measured = counts["measured"]
        print(
            f"{tier.capitalize()}: {len(rows)} rules | "
            f"{counts['automated']} verified locally | {counts['reviewed']} reviewed | {counts['exempt']} exempt | "
            f"{measured if measured_verified else 0} measured verified | "
            f"{0 if measured_verified else measured} measured unverified | "
            f"{counts['manual']} manual | {counts['open']} open"
        )
        for rule in rows:
            conclusion = rule["review"]["rationale"] if rule["status"] in DECISIONS else rule["requirement"]
            status = rule["status"]
            if status == "measured":
                status = "measured verified" if measured_verified else "measured unverified"
            print(f"  [{status}] {rule['id']}: {conclusion}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("inventory", "readiness"), default="inventory")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository containing the quality inventory")
    parser.add_argument("--upstream-source", type=Path, help="compare a local official hassfest source snapshot")
    parser.add_argument("--review-scope", metavar="RULE", help="print the current source scope for a protected review")
    parser.add_argument("--validate-sha", metavar="SHA", help="verify live release Validate evidence for this commit")
    args = parser.parse_args(argv)
    if args.validate_sha is not None and (args.mode != "readiness" or args.review_scope is not None):
        parser.error("--validate-sha requires readiness mode without --review-scope")
    root = args.root.resolve()
    try:
        canonical, expected = load_canonical(root)
        if args.upstream_source is not None:
            assert_rules_match(load_upstream_rules(args.upstream_source), expected)
        inventory = load_inventory(root, expected)
        if args.review_scope is not None:
            name = args.review_scope
            if name not in inventory or name in MEASURED_RULES or name in VERIFIERS:
                raise InvalidInventory(f"{name}: no supported manual review scope")
            rule = inventory[name]
            refs = validate_evidence(root, rule)
            scopes = {"reviewed": review_scope(root, rule, "reviewed", refs)}
            if name in EXEMPTIBLE_RULES:
                scopes["exempt"] = review_scope(root, rule, "exempt", refs)
            print(json.dumps(scopes, indent=2))
            return 0
        validate_proofs(root, inventory)
        if args.validate_sha is not None:
            confirm_validate(root, args.validate_sha)
    except (InvalidInventory, OSError, SyntaxError, UnicodeError, json.JSONDecodeError) as error:
        print(f"Invalid quality inventory or evidence: {error}", file=sys.stderr)
        return 2

    print(f"Home Assistant Integration Quality Scale | Core {canonical['core_release']} | local fork evidence")
    measured_verified = args.validate_sha is not None
    report(inventory, measured_verified)
    outstanding = sum(
        rule["status"] in ("manual", "open") or (rule["status"] == "measured" and not measured_verified)
        for rule in inventory.values()
    )
    if args.mode == "readiness" and outstanding:
        print(f"Local readiness blocked by {outstanding} rules with unresolved or unverified obligations.")
        return 1
    print(f"{args.mode.capitalize()} checks passed. Outstanding rules: {outstanding}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
