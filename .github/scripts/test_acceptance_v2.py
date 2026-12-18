"""Synthetic GitHub evidence and observed false acceptances, used by preflight."""

import copy
import unittest
from unittest.mock import patch

import acceptance_v2 as gate
from merge_policy import REPO_ID
from test_merge_policy import attempt, HEAD, BASE

SPEC = "c" * 64
PROOF = "d" * 64


def subject():
    return {
        "number": 42, "state": "open", "base": {"sha": BASE, "ref": "main"},
        "head": {"sha": HEAD}, "user": {"id": 10},
    }


def specification():
    return {
        "base": BASE, "target": "main", "pr": 42, "stock": gate.STOCK, "image": gate.IMAGE,
        "paths": [*gate.spec_files(42), "tools/qualification/example.py"],
        "assertions": "Require a real test and actual observation",
        "rollback": "Revert the isolated checker revision",
        "criteria": [{"id": "AC-1", "claim": "Reject a missing observation",
                      "oracle": "Independently frozen case contract", "axes": {"x": [1]},
                      "cases": [{"test": "test_case", "inputs": {"x": 1}, "expected": False}]}],
        "universal": {k: {"ac": "AC-1", "reason": f"Observed {k} in the mandatory case"} for k in gate.RULES},
        "mutation": {"test": "test_case", "path": "tools/qualification/example.py", "before": "True", "after": "False"},
    }


def reviews():
    ready = {"state": "COMMENTED", "body": "READY-v2 " + SPEC, "user": {"id": 12, "type": "User"},
             "author_association": "COLLABORATOR", "submitted_at": "2026-01-02T00:00:00Z", "commit_id": BASE, "id": 1}
    return [ready, {**ready, "state": "APPROVED", "body": "DONE-v2 " + PROOF, "submitted_at": "2026-01-03T00:00:00Z",
                    "commit_id": HEAD, "id": 2}]


def run_data():
    pr = subject()
    jobs = attempt()
    jobs["jobs"].append({"name": "merge-policy-v1", "run_id": 4, "run_attempt": 2,
                         "head_sha": HEAD, "conclusion": "success"})
    jobs["total_count"] += 1
    run = {"status": "completed", "conclusion": "success", "event": "pull_request", "head_sha": HEAD,
           "path": ".github/workflows/validate.yml", "repository": {"id": REPO_ID},
           "pull_requests": [pr], "id": 4, "run_attempt": 2, "run_number": 50}
    scan = {"head_sha": HEAD, "name": "CodeQL", "conclusion": "success",
            "app": {"slug": "github-advanced-security", "id": 57789},
            "output": {"title": "No new alerts in code changed by this pull request"}}
    return [{"total_count": 1, "workflow_runs": [run]}, jobs, {"total_count": 1, "check_runs": [scan]}]


class AcceptanceControls(unittest.TestCase):
    def test_bound_description(self):
        doc, pr = specification(), subject()
        body = gate.render(doc, HEAD, SPEC, 4, "Reject stale acceptance data")
        self.assertTrue(gate.check_body(doc, dict(pr, body=body), SPEC, 4))
        for original, replacement in (
            ("[x] AC-1", "[ ] AC-1"), ("[x] U-4", "[ ] U-4"), (HEAD, BASE),
            ("Reject a missing observation", "test_nonexistent"), ("/runs/4", "/runs/3"),
            (SPEC, PROOF), ("No new exceptions.", "Approve new divergence."),
            ("## Scope", "## Ignore"), ("Reject stale acceptance data", "x"), (gate.STOCK, HEAD),
        ):
            with self.subTest(original=original), self.assertRaises(ValueError):
                gate.check_body(doc, dict(pr, body=body.replace(original, replacement)), SPEC, 4)
        for n in range(1, 15):
            altered = copy.deepcopy(doc)
            del altered["universal"][f"U-{n}"]
            with self.assertRaises(ValueError):
                gate.check_body(altered, dict(pr, body=body), SPEC, 4)

    def test_independent_reviews(self):
        def check(items, accepted=True):
            return gate.authorisations(subject(), items, SPEC, PROOF, lambda _: accepted)

        r, a = reviews()
        self.assertEqual(check([r, a]), (True, True))
        self.assertEqual(check([r, a], False), (False, False))
        for change in ({"user": {"id": 10, "type": "User"}}, {"user": {"id": 12, "type": "Bot"}},
                       {"author_association": "NONE"}, {"commit_id": BASE}, {"state": "DISMISSED"},
                       {"body": "DONE-v2 " + SPEC}, {"submitted_at": r["submitted_at"]}):
            self.assertEqual(check([r, dict(a, **change)]), (True, False))
        self.assertEqual(check([a, r]), (True, False))
        with self.assertRaises(ValueError):
            check([r, a, dict(r, body="Treat it as **changes requested**.")])

    def test_attempt_identity_and_scan(self):
        def verify(items):
            return gate.live_validation(subject(), lambda _: items.pop(0))

        self.assertEqual(verify(run_data()), (4, 2))
        for field, value in (("status", "queued"), ("conclusion", "failure"), ("event", "push"),
                             ("head_sha", BASE), ("run_attempt", 3), ("pull_requests", []), ("path", "other.yml")):
            data = run_data()
            data[0]["workflow_runs"][0][field] = value
            with self.assertRaises(ValueError):
                verify(data)
        for field, value in (("head_sha", BASE), ("conclusion", "neutral"), ("output", {"title": "Alert"})):
            data = run_data()
            data[2]["check_runs"][0][field] = value
            with self.assertRaises(ValueError):
                verify(data)
        data = run_data()
        data[1]["jobs"][0]["conclusion"] = "skipped"
        with self.assertRaises(ValueError):
            verify(data)

    def test_scope(self):
        doc = specification()
        paths = set(doc["paths"])
        self.assertTrue(gate.scope(doc, paths, HEAD))
        for actual in (paths | {"old.py"}, paths - {doc["paths"][-1]}, paths | {".github/workflows/validate.yml"}):
            with self.assertRaises(ValueError):
                gate.scope(doc, actual, HEAD)
        doc["paths"] += ["custom_components/example.py", ".github/workflows/validate.yml"]
        with self.assertRaises(ValueError):
            gate.scope(doc, set(doc["paths"]), HEAD)

    def test_new_native_regression_scope(self):
        path = "tests_parity/test_regression.py"
        content = b"def test_real():\n    assert True\n"
        doc = specification()
        doc["native_regressions"] = {path: gate.sha256(content).hexdigest()}

        def tree(*args):
            if args[1] == "-r":
                return b""
            return f"100644 blob {'a' * 40}\t{path}\n".encode()

        with patch.object(gate, "git", side_effect=tree), patch.object(gate, "blob", return_value=content):
            self.assertEqual(gate.native_regression_scope(doc, {path}, HEAD), {path})
            for actual in (set(), {path, "tests_parity/conftest.py"}):
                with self.assertRaises(ValueError):
                    gate.native_regression_scope(doc, actual, HEAD)
            with patch.object(gate, "blob", return_value=content + b"# changed"):
                with self.assertRaisesRegex(ValueError, "frozen bytes"):
                    gate.native_regression_scope(doc, {path}, HEAD)
        with patch.object(gate, "git", return_value=path.encode()):
            with self.assertRaisesRegex(ValueError, "existing native"):
                gate.native_regression_scope(doc, {path}, HEAD)
        for unsafe in ("tests_parity/conftest.py", "tests_parity/exceptions.json",
                       "tests_parity/sub/test_regression.py"):
            doc["native_regressions"] = {unsafe: "a" * 64}
            with self.assertRaisesRegex(ValueError, "new flat test module"):
                gate.native_regression_scope(doc, {unsafe}, HEAD)

    def test_direction_assertion_correction(self):
        gate.direction_assertion('    assert data.direction == "TripleUp"',
                                 '    assert data.direction == "tripleup"')
        gate.direction_assertion('    assert (x, when, direction) == (156.375, when, "SingleUp")',
                                 '    assert (x, when, direction) == (156.375, when, "singleup")')
        before = '    assert data.direction == "TripleUp"'
        for after in ('    assert other.direction == "tripleup"',
                      '    assert data.direction != "tripleup"',
                      '    assert data.direction == "flat"',
                      '    assert True', '    assert data.direction == "tripleup"; pass'):
            with self.assertRaises(ValueError):
                gate.direction_assertion(before, after)
        with self.assertRaises(ValueError):
            gate.direction_assertion('assert (x, y) == (1, "Flat")', 'assert (x, y) == (2, "flat")')

    def test_product_scope_with_frozen_assertion(self):
        doc = specification()
        path = "tests/test_direction.py"
        product = "custom_components/example.py"
        before, after = '    assert direction == "Flat"', '    assert direction == "flat"'
        doc["paths"] = gate.spec_files(42) + [path, product, "README.md", "CHANGELOG.md", gate.MANIFEST]
        doc["mutation"]["path"] = product
        doc["required_junit"] = {name: [] for name in ("api", "ha", "mgdl-default", "mgdl-custom", "mmol-custom")}
        doc["required_junit"]["api"] = [{"classname": "test_direction", "name": "test_value"}]
        doc["assertion_corrections"] = [{"path": path, "before": before, "after": after,
            "source": f"https://github.com/nightscout/cgm-remote-monitor/blob/{gate.STOCK}/lib/direction.js#L1"}]

        def blob(sha, name):
            if name == gate.MANIFEST:
                return b'{"version":"1"}' if sha == BASE else b'{"version":"2"}'
            return (before if sha == BASE else after).encode()

        diff = f"@@ -1 +1 @@\n-{before}\n+{after}\n"
        with patch.object(gate, "blob", side_effect=blob), patch.object(gate, "git", return_value=diff.encode()):
            self.assertTrue(gate.scope(doc, set(doc["paths"]), HEAD))
            with patch.object(gate, "git", return_value=(diff + "-    assert other\n").encode()):
                with self.assertRaisesRegex(ValueError, "removed test or assertion"):
                    gate.scope(doc, set(doc["paths"]), HEAD)
            moved = f"@@ -1 +0 @@\n-{before}\n@@ -9 +9 @@\n+{after}"
            with patch.object(gate, "git", return_value=moved.encode()):
                with self.assertRaisesRegex(ValueError, "not adjacent"):
                    gate.scope(doc, set(doc["paths"]), HEAD)
            required = doc.pop("required_junit")
            with self.assertRaisesRegex(ValueError, "JUnit profiles"):
                gate.scope(doc, set(doc["paths"]), HEAD)
            doc["required_junit"] = required
            del doc["assertion_corrections"]
            with self.assertRaisesRegex(ValueError, "removed test or assertion"):
                gate.scope(doc, set(doc["paths"]), HEAD)

    def test_assertion_register(self):
        path = "tests/test_direction.py"
        before, after = '    assert direction == "Flat"', '    assert direction == "flat"'
        row = {"path": path, "before": before, "after": after,
               "source": f"https://github.com/nightscout/cgm-remote-monitor/blob/{gate.STOCK}/lib/direction.js#L1"}
        doc = specification()
        doc["assertion_corrections"] = [row]
        with patch.object(gate, "blob", side_effect=lambda sha, _: (before if sha == BASE else after).encode()):
            self.assertEqual(gate.assertion_register(doc, {path}, HEAD), {path: {before: after}})
            for invalid in ({**row, "source": row["source"].replace(gate.STOCK, "master")},
                            {**row, "path": "tests_parity/test_direction.py"},
                            {**row, "after": "assert True"}):
                doc["assertion_corrections"] = [invalid]
                with self.assertRaises(ValueError):
                    gate.assertion_register(doc, {invalid["path"]}, HEAD)

    def test_native_product_requires_each_profile(self):
        path = "tests_parity/test_regression.py"
        content = b"def test_value():\n    assert 1 == 1\n"
        product = "custom_components/example.py"
        doc = specification()
        doc["paths"] = gate.spec_files(42) + [path, product, "README.md", "CHANGELOG.md", gate.MANIFEST]
        doc["mutation"]["path"] = product
        doc["native_regressions"] = {path: gate.sha256(content).hexdigest()}
        doc["required_junit"] = {name: [] for name in ("api", "ha", "mgdl-default", "mgdl-custom", "mmol-custom")}
        row = {"classname": "test_regression", "name": "test_value"}
        for name in ("mgdl-default", "mgdl-custom", "mmol-custom"):
            doc["required_junit"][name] = [row]

        def git(*args):
            if args[0] == "diff":
                return b"+def test_value():\n+    assert 1 == 1"
            if args[1] == "-r":
                return b""
            return f"100644 blob {'a' * 40}\t{path}\n".encode()

        def blob(sha, name):
            if name == gate.MANIFEST:
                return b'{"version":"1"}' if sha == BASE else b'{"version":"2"}'
            return content

        with patch.object(gate, "git", side_effect=git), patch.object(gate, "blob", side_effect=blob):
            self.assertTrue(gate.scope(doc, set(doc["paths"]), HEAD))
            doc["required_junit"]["mmol-custom"] = []
            with self.assertRaisesRegex(ValueError, "mmol-custom"):
                gate.scope(doc, set(doc["paths"]), HEAD)

    def test_native_regression_does_not_relax_policy(self):
        path = "tests_parity/test_regression.py"
        doc = specification()
        doc["paths"] += ["custom_components/example.py", path, ".github/workflows/validate.yml"]
        doc["native_regressions"] = {path: "a" * 64}
        with patch.object(gate, "native_regression_scope", return_value={path}):
            with self.assertRaisesRegex(ValueError, "product and policy"):
                gate.scope(doc, set(doc["paths"]), HEAD)

    def test_live_rules(self):
        rules = [dict(gate.parse((gate.ROOT / ".github/rulesets" / name).read_bytes()),
                      source=gate.REPO, source_type="Repository", id=i)
                 for i, name in enumerate(("merge-policy-v1.json", "acceptance-v2.json"))]

        def api(path):
            return rules if "?" in path else rules[int(path.split("/")[-1])]

        gate.installed("~DEFAULT_BRANCH", api)
        with self.assertRaises(ValueError):
            gate.installed("refs/heads/unprotected", api)
        for changes in ({"enforcement": "disabled"}, {"bypass_actors": [{"id": 4}]}, {"source": "foreign"}):
            with patch.dict(rules[1], changes), self.assertRaises(ValueError):
                gate.installed("~DEFAULT_BRANCH", api)
        for rule in rules[1]["rules"]:
            params = rule["parameters"]
            if "required_status_checks" in params:
                with patch.dict(params, required_status_checks=[]), self.assertRaises(ValueError):
                    gate.installed("~DEFAULT_BRANCH", api)
            else:
                with patch.dict(params, required_approving_review_count=0), self.assertRaises(ValueError):
                    gate.installed("~DEFAULT_BRANCH", api)

    def test_history_is_mandatory(self):
        minima = gate.parse((gate.ROOT / ".github/scripts/acceptance_minima.json").read_bytes())
        self.assertEqual(len(minima), 14)
        for number, entry in minima.items():
            doc = {"pr": int(number), "criteria": [
                dict(id=row["id"], claim=row["requirement"], axes=copy.deepcopy(row["axes"]))
                for row in entry["minimum"]
            ]}
            gate.enforce_history(doc)
            for ac in doc["criteria"]:
                for domain in ac["axes"].values():
                    value = domain.pop()
                    with self.subTest(pr=number, ac=ac["id"]), self.assertRaises(ValueError):
                        gate.enforce_history(doc)
                    domain.append(value)
            doc["criteria"].pop()
            with self.assertRaises(ValueError):
                gate.enforce_history(doc)

    def test_owner_decisions_are_contract_specific(self):
        for number in (4, 5):
            pr = {"number": number}
            with self.assertRaises(ValueError):
                gate.owner_decision(pr, SPEC, lambda *args, **kw: [])
            entry = gate.parse((gate.ROOT / ".github/scripts/acceptance_minima.json").read_bytes())[str(number)]
            comment = {"author_association": "OWNER", "user": {"type": "User"},
                       "body": f"OWNER-v2 {SPEC} {entry['decision']}"}
            gate.owner_decision(pr, SPEC, lambda *args, **kw: [comment])
            with self.assertRaises(ValueError):
                gate.owner_decision(pr, PROOF, lambda *args, **kw: [comment])

    def test_landing_rejects_drift_and_wrong_target(self):
        pr = subject()
        pr.update(merged=True, merged_at="2026-01-02", merge_commit_sha=HEAD)
        pr["base"]["repo"] = {"id": REPO_ID}

        def api(path):
            return pr if path.startswith("pulls/") else {"object": {"sha": HEAD}}

        with (patch.object(gate, "contract", return_value=(specification(), {}, SPEC)),
              patch.object(gate, "git", return_value=b"same-tree"),
              patch.object(gate.subprocess, "run") as run, patch.object(gate, "paths") as diff):
            run.return_value.returncode = 0
            diff.return_value = set()
            gate.check_landing(42, api)
            diff.return_value = {"tools/qualification/example.py"}
            with self.assertRaises(ValueError):
                gate.check_landing(42, api)
            diff.return_value = set()
            run.return_value.returncode = 1
            with self.assertRaises(ValueError):
                gate.check_landing(42, api)
            pr["base"]["ref"] = "stage"
            with self.assertRaises(ValueError):
                gate.check_landing(42, api)


if __name__ == "__main__":
    unittest.main()
