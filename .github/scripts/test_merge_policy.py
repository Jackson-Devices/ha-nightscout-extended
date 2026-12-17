"""Negative controls for merge eligibility. All data here is synthetic."""

import copy
import json
import unittest

from check_workflow_gates import VALIDATE_GATES
from merge_policy import (
    CHECKS, DEPENDENCIES, GATE, LEAVES, OUTSIDE_PR, POLICY, REPO_ID,
    blocking_reviews, verify_dependencies, verify_jobs, verify_subject,
)

HEAD = "a" * 40
BASE = "b" * 40
ACTION = "Run actions/dependency-review-action@" + "f" * 40
DONE = {"status": "completed", "conclusion": "success"}


def attempt():
    jobs = []
    for name in sorted(LEAVES):
        steps = [{"name": "Run check", **DONE}]
        if name == "dependency-review":
            steps = [{"name": OUTSIDE_PR, **DONE, "conclusion": "skipped"}, {"name": ACTION, **DONE}]
        jobs.append({"name": name, "steps": steps, "run_id": 4, "run_attempt": 2, "head_sha": HEAD, **DONE})
    return {"total_count": len(jobs), "jobs": jobs}


class AttemptTests(unittest.TestCase):
    def test_direct_result_and_gate_membership(self):
        self.assertEqual(DEPENDENCIES | {GATE}, VALIDATE_GATES)
        needs = {name: {"result": "success"} for name in DEPENDENCIES}
        verify_dependencies(needs)
        for result in ("skipped", "failure", "cancelled", None):
            with self.assertRaises(ValueError):
                verify_dependencies({**needs, "qualification": {"result": result}})
        del needs["qualification"]
        with self.assertRaises(ValueError):
            verify_dependencies(needs)

    def test_full_attempt_with_pending_aggregate_and_branch_proof(self):
        data = attempt()
        data["jobs"].extend([{"name": GATE, "status": "in_progress"}, {"name": "release-proof"}])
        data["total_count"] += 2
        verify_jobs(data, 4, 2, HEAD, True)

    def test_every_leaf_must_be_present_once(self):
        for index in range(len(LEAVES)):
            data = attempt()
            extra = data["jobs"].pop(index)
            data["total_count"] -= 1
            with self.assertRaises(ValueError):
                verify_jobs(data, 4, 2, HEAD, True)
            data["jobs"].extend([extra, extra])
            data["total_count"] += 2
            with self.assertRaises(ValueError):
                verify_jobs(data, 4, 2, HEAD, True)

    def test_bad_attempt_or_job_is_rejected(self):
        for change in (
            {"run_id": 5}, {"run_attempt": 1}, {"head_sha": BASE}, {"status": "queued"}, {"steps": []},
            *({"conclusion": state} for state in ("failure", "cancelled", "skipped", "neutral", "timed_out", None)),
        ):
            data = attempt()
            data["jobs"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify_jobs(data, 4, 2, HEAD, True)
        data = attempt()
        data["total_count"] += 1
        with self.assertRaises(ValueError):
            verify_jobs(data, 4, 2, HEAD, True)

    def test_success_with_skipped_step_fails(self):
        for job in attempt()["jobs"]:
            data = attempt()
            target = next(row for row in data["jobs"] if row["name"] == job["name"])
            target["steps"][-1]["conclusion"] = "skipped"
            with self.subTest(job=job["name"]), self.assertRaises(ValueError):
                verify_jobs(data, 4, 2, HEAD, True)

    def test_only_the_inapplicable_dependency_step_may_skip(self):
        data = attempt()
        steps = next(row["steps"] for row in data["jobs"] if row["name"] == "dependency-review")
        with self.assertRaises(ValueError):
            verify_jobs(data, 4, 2, HEAD, False)
        steps[0]["conclusion"], steps[1]["conclusion"] = "success", "skipped"
        verify_jobs(data, 4, 2, HEAD, False)
        with self.assertRaises(ValueError):
            verify_jobs(data, 4, 2, HEAD, True)


class SubjectTests(unittest.TestCase):
    def setUp(self):
        repo = {"id": REPO_ID, "default_branch": "main"}
        self.pr = {
            "number": 3, "state": "open",
            "head": {"sha": HEAD, "ref": "work", "repo": repo},
            "base": {"sha": BASE, "ref": "main", "repo": repo},
        }
        self.event = {"pull_request": copy.deepcopy(self.pr)}

    def check(self, parents=(BASE, HEAD)):
        return verify_subject(self.event, self.pr, list(parents), ["~DEFAULT_BRANCH", "refs/heads/stage"])

    def test_current_main_and_named_stack_only(self):
        self.assertEqual(self.check(), HEAD)
        for ref in ("stage", "unlisted"):
            self.pr["base"]["ref"] = self.event["pull_request"]["base"]["ref"] = ref
            if ref == "stage":
                self.assertEqual(self.check(), HEAD)
            else:
                with self.assertRaises(ValueError):
                    self.check()

    def test_stale_head_or_base_and_wrong_parents(self):
        for pair in ((HEAD, BASE), (HEAD,), (BASE, BASE), (BASE, HEAD, HEAD)):
            with self.assertRaises(ValueError):
                self.check(pair)
        for side in ("base", "head"):
            for key in ("ref", "sha"):
                original = self.pr[side][key]
                self.pr[side][key] = "d" * 40
                with self.assertRaises(ValueError):
                    self.check()
                self.pr[side][key] = original


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.block = {
            "id": 18, "state": "COMMENTED", "author_association": "OWNER", "user": {"id": 7},
            "body": "> Treat it as **changes requested**.", "commit_id": BASE,
        }
        self.clear = {**self.block, "id": 19, "commit_id": HEAD, "body": f"Resolved blocking review #18 at {HEAD}"}

    def test_markdown_marker_survives_push_and_unrelated_review(self):
        markers = (
            "Treat it as **changes requested**.", "treat as changes requested", "Treat this as\nchanges requested",
        )
        for marker in markers:
            blocked = {**self.block, "body": marker}
            self.assertEqual(blocking_reviews([blocked, {**self.clear, "body": "OK"}], HEAD), ([], [18]))

    def test_resolution_needs_same_reviewer_exact_head_and_explicit_id(self):
        self.assertEqual(blocking_reviews([self.block, self.clear], HEAD), ([], []))
        for change in ({"user": {"id": 8}}, {"commit_id": BASE}, {"body": f"Resolved blocking review #99 at {HEAD}"}):
            self.assertEqual(blocking_reviews([self.block, {**self.clear, **change}], HEAD), ([], [18]))
        self.assertEqual(blocking_reviews([self.block, self.clear], BASE), ([], [18]))

    def test_formal_request_cannot_be_cleared_by_comment(self):
        formal = {**self.block, "state": "CHANGES_REQUESTED"}
        self.assertEqual(blocking_reviews([formal, self.clear], HEAD), ([7], []))
        self.assertEqual(blocking_reviews([formal, {**self.clear, "state": "APPROVED"}], HEAD), ([], []))


class RulesetTests(unittest.TestCase):
    def test_install_payload_requires_every_context_on_the_actions_app(self):
        doc = json.loads(POLICY.read_text(encoding="utf-8"))
        self.assertEqual((doc["target"], doc["enforcement"], doc["bypass_actors"]), ("branch", "active", []))
        refs = doc["conditions"]["ref_name"]
        self.assertEqual(refs["exclude"], [])
        self.assertIn("~DEFAULT_BRANCH", refs["include"])
        self.assertIn("refs/heads/qa/handback-evidence", refs["include"])
        rules = {item["type"]: item["parameters"] for item in doc["rules"]}
        self.assertTrue(rules["pull_request"]["required_review_thread_resolution"])
        checks = rules["required_status_checks"]
        self.assertTrue(checks["strict_required_status_checks_policy"])
        self.assertFalse(checks["do_not_enforce_on_create"])
        self.assertCountEqual(checks["required_status_checks"],
                              [{"context": name, "integration_id": 15368} for name in CHECKS])
        self.assertEqual(rules["code_scanning"]["code_scanning_tools"], [
            {"tool": "CodeQL", "security_alerts_threshold": "high_or_higher", "alerts_threshold": "errors"},
        ])


if __name__ == "__main__":
    unittest.main()
