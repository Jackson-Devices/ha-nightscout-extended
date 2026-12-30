"""Negative controls for merge eligibility, blocking reviews, and ruleset templates."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from check_workflow_gates import VALIDATE_GATES
from merge_policy import (
    CODEQL_APP_ID,
    DEPENDENCIES,
    GATE,
    LEAVES,
    OUTSIDE_PR,
    REPO_ID,
    blocking_reviews,
    verify_codeql_check,
    verify_dependencies,
    verify_jobs,
    verify_live_rulesets,
    verify_ruleset_templates,
    verify_subject,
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
                verify_dependencies({**needs, "parity": {"result": result}})
        del needs["parity"]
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
            {"run_id": 5},
            {"run_attempt": 1},
            {"head_sha": BASE},
            {"status": "queued"},
            {"steps": []},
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


class CodeQLCheckTests(unittest.TestCase):
    def run_entry(self, **changes):
        return {
            "id": 100,
            "name": "CodeQL",
            "head_sha": HEAD,
            "app": {"id": CODEQL_APP_ID},
            "status": "completed",
            "conclusion": "success",
            **changes,
        }

    def test_completed_success_from_ghas_passes(self):
        verify_codeql_check({"check_runs": [self.run_entry()]}, HEAD)

    def test_spoofed_missing_pending_or_failed_codeql_is_rejected(self):
        for runs in (
            [],
            [self.run_entry(app={"id": 99999})],
            [self.run_entry(head_sha=BASE)],
            [self.run_entry(status="in_progress", conclusion=None)],
            [self.run_entry(conclusion="failure")],
            [self.run_entry(conclusion="action_required")],
            [self.run_entry(conclusion="neutral")],
        ):
            with self.subTest(runs=runs), self.assertRaises(ValueError):
                verify_codeql_check({"check_runs": runs}, HEAD)


class SubjectTests(unittest.TestCase):
    def setUp(self):
        repo = {"id": REPO_ID, "default_branch": "main"}
        self.pr = {
            "number": 3,
            "state": "open",
            "head": {"sha": HEAD, "ref": "work", "repo": repo},
            "base": {"sha": BASE, "ref": "main", "repo": repo},
        }
        self.event = {"pull_request": copy.deepcopy(self.pr)}

    def check(self, parents=(BASE, HEAD)):
        return verify_subject(self.event, self.pr, list(parents), ["~DEFAULT_BRANCH"])

    def test_default_branch_only(self):
        self.assertEqual(self.check(), HEAD)
        self.pr["base"]["ref"] = self.event["pull_request"]["base"]["ref"] = "unlisted"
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
            "id": 18,
            "state": "COMMENTED",
            "author_association": "OWNER",
            "user": {"id": 7},
            "body": "> Treat it as **changes requested**.",
            "commit_id": BASE,
        }
        self.clear = {
            **self.block,
            "id": 19,
            "commit_id": HEAD,
            "body": f"Resolved blocking review #18 at {HEAD}",
        }

    def test_markdown_marker_survives_push_and_unrelated_review(self):
        markers = (
            "Treat it as **changes requested**.",
            "treat as changes requested",
            "Treat this as\nchanges requested",
        )
        for marker in markers:
            blocked = {**self.block, "body": marker}
            self.assertEqual(blocking_reviews([blocked, {**self.clear, "body": "OK"}], HEAD), ([], [18]))

    def test_resolution_needs_same_reviewer_exact_head_and_explicit_id(self):
        self.assertEqual(blocking_reviews([self.block, self.clear], HEAD), ([], []))
        for change in (
            {"user": {"id": 8}},
            {"commit_id": BASE},
            {"body": f"Resolved blocking review #99 at {HEAD}"},
        ):
            self.assertEqual(blocking_reviews([self.block, {**self.clear, **change}], HEAD), ([], [18]))
        self.assertEqual(blocking_reviews([self.block, self.clear], BASE), ([], [18]))

    def test_formal_request_cannot_be_cleared_by_comment(self):
        formal = {**self.block, "state": "CHANGES_REQUESTED"}
        self.assertEqual(blocking_reviews([formal, self.clear], HEAD), ([7], []))
        self.assertEqual(blocking_reviews([formal, {**self.clear, "state": "APPROVED"}], HEAD), ([], []))


class RulesetTemplateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        shutil.copytree(Path(".github/rulesets"), self.root / ".github/rulesets")
        shutil.copyfile(Path(".github/CODEOWNERS"), self.root / ".github/CODEOWNERS")

    def mutate(self, filename, fn):
        path = self.root / ".github/rulesets" / filename
        doc = json.loads(path.read_text(encoding="utf-8"))
        fn(doc)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def test_committed_rulesets_and_codeowners_pass(self):
        verify_ruleset_templates()
        verify_ruleset_templates(self.root)

    def test_hard_floor_rejects_bypass_or_weakened_thresholds_or_dropped_check(self):
        self.mutate("01-medical-ci-hard-floor.json", lambda d: d["bypass_actors"].append({"actor_id": 5}))
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

        shutil.copyfile(Path(".github/rulesets/01-medical-ci-hard-floor.json"),
                        self.root / ".github/rulesets/01-medical-ci-hard-floor.json")
        self.mutate(
            "01-medical-ci-hard-floor.json",
            lambda d: next(r for r in d["rules"] if r["type"] == "required_status_checks")["parameters"][
                "required_status_checks"
            ].pop(),
        )
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

        shutil.copyfile(Path(".github/rulesets/01-medical-ci-hard-floor.json"),
                        self.root / ".github/rulesets/01-medical-ci-hard-floor.json")
        self.mutate(
            "01-medical-ci-hard-floor.json",
            lambda d: next(r for r in d["rules"] if r["type"] == "code_scanning")["parameters"][
                "code_scanning_tools"
            ][0].update(security_alerts_threshold="high_or_higher"),
        )
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

    def test_review_and_tag_rulesets_and_codeowners_cannot_be_weakened(self):
        self.mutate(
            "02-review-and-approval.json",
            lambda d: d["rules"][0]["parameters"].update(require_code_owner_review=False),
        )
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

        shutil.copyfile(Path(".github/rulesets/02-review-and-approval.json"),
                        self.root / ".github/rulesets/02-review-and-approval.json")
        self.mutate("04-immutable-release-tags.json", lambda d: d["bypass_actors"].append({"actor_id": 5}))
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

        shutil.copyfile(Path(".github/rulesets/04-immutable-release-tags.json"),
                        self.root / ".github/rulesets/04-immutable-release-tags.json")
        (self.root / ".github/CODEOWNERS").write_text("# empty\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            verify_ruleset_templates(self.root)

    def test_issue_and_inline_comment_blocking_and_trailing_note_clear(self):
        author = {"id": 7}
        issue_block = {
            "id": 201,
            "author_association": "OWNER",
            "user": author,
            "body": "Please treat this as changes requested.",
            "created_at": "2026-12-30T10:00:00Z",
        }
        issue_clear = {
            "id": 202,
            "author_association": "OWNER",
            "user": author,
            "body": f"Resolved blocking comment #201 at {HEAD}. Looks good now!",
            "created_at": "2026-12-30T11:00:00Z",
        }
        inline_block = {
            "id": 301,
            "author_association": "OWNER",
            "user": author,
            "body": "treat as changes requested",
            "commit_id": BASE,
            "created_at": "2026-12-30T10:05:00Z",
        }
        inline_clear_stale = {
            "id": 302,
            "author_association": "OWNER",
            "user": author,
            "body": f"Resolved blocking review-comment #301 at {HEAD}",
            "commit_id": BASE,
            "created_at": "2026-12-30T11:05:00Z",
        }
        inline_clear_head = {
            **inline_clear_stale,
            "id": 303,
            "commit_id": HEAD,
            "created_at": "2026-12-30T11:10:00Z",
        }
        self.assertEqual(blocking_reviews([], HEAD, issue_comments=[issue_block]), ([], [201]))
        self.assertEqual(blocking_reviews([], HEAD, issue_comments=[issue_block, issue_clear]), ([], []))
        self.assertEqual(blocking_reviews([], HEAD, review_comments=[inline_block, inline_clear_stale]), ([], [301]))
        self.assertEqual(
            blocking_reviews([], HEAD, review_comments=[inline_block, inline_clear_stale, inline_clear_head]),
            ([], []),
        )
        reblock = {
            "id": 203,
            "author_association": "OWNER",
            "user": author,
            "body": "Treat as changes requested again",
            "created_at": "2026-12-30T12:00:00Z",
        }
        self.assertEqual(blocking_reviews([], HEAD, issue_comments=[issue_block, issue_clear, reblock]), ([], [203]))

    def test_verify_live_rulesets_matches_templates_and_rejects_drift(self):
        docs = {
            idx: json.loads((self.root / ".github/rulesets" / fname).read_text(encoding="utf-8"))
            for idx, fname in enumerate(sorted(p.name for p in (self.root / ".github/rulesets").glob("*.json")), 1)
        }

        def make_fetcher(overrides=None, drop_id=None):
            live = {k: copy.deepcopy(v) for k, v in docs.items() if k != drop_id}
            if overrides:
                overrides(live)

            def fetch(path, paginate=False):
                if path == "rulesets":
                    return [{"id": k, "name": v["name"]} for k, v in live.items()]
                rid = int(path.split("/", 1)[1])
                return live[rid]

            return fetch

        verify_live_rulesets(fetch_api=make_fetcher(), root=self.root)
        with self.assertRaises(ValueError):
            verify_live_rulesets(fetch_api=make_fetcher(drop_id=4), root=self.root)
        with self.assertRaises(ValueError):
            verify_live_rulesets(
                fetch_api=make_fetcher(overrides=lambda d: d[1]["bypass_actors"].append({"actor_id": 5})),
                root=self.root,
            )


if __name__ == "__main__":
    unittest.main()
