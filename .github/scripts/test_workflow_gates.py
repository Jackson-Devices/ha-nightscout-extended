"""Negative controls for the workflow gate checked by each preflight."""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from check_workflow_gates import WorkflowLoader, validate, verify_release_validation


class WorkflowGateTests(unittest.TestCase):
    def setUp(self):
        self.source = Path.cwd()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.workflows = self.root / ".github/workflows"
        shutil.copytree(self.source / ".github/workflows", self.workflows)

    def change(self, filename, mutation):
        path = self.workflows / filename
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=WorkflowLoader)
        mutation(document)
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    def assert_rejected(self, error):
        found = validate(self.root)
        self.assertTrue(any(error in issue for issue in found), found)

    def test_current_workflows_are_accepted(self):
        self.assertEqual(validate(self.root), [])

    def test_new_automatic_entrance_is_rejected(self):
        (self.workflows / "extra.yaml").write_text("on: push\njobs: {}\n", encoding="utf-8")
        self.assert_rejected("extra.yaml: unexpected workflow")

    def test_new_ungated_job_is_rejected(self):
        self.change("validate.yml", lambda document: document["jobs"].update(extra={"runs-on": "ubuntu-latest"}))
        self.assert_rejected("extra must directly need preflight")

    def test_job_cannot_override_failed_preflight(self):
        self.change("release.yml", lambda document: document["jobs"]["release"].update({"if": "always()"}))
        self.assert_rejected("release has an unapproved gate condition")

    def test_preflight_cannot_skip(self):
        self.change("validate.yml", lambda document: document["jobs"]["preflight"].update({"if": False}))
        self.assert_rejected("preflight must be an unconditional same-commit call")

    def test_preflight_failure_cannot_be_ignored(self):
        self.change(
            "workflow-lint.yml",
            lambda document: document["jobs"]["workflow-lint"]["steps"][2].update({"continue-on-error": True}),
        )
        self.assert_rejected("workflow-lint cannot use continue-on-error")

    def test_codeql_cannot_assert_preflight_via_input(self):
        self.change(
            "codeql.yml",
            lambda document: document["jobs"]["scan"].update({"with": {"preflight_passed": True}}),
        )
        self.assert_rejected("scan must not take caller inputs")

    def test_reusable_job_cannot_drop_the_caller_requirement(self):
        self.change("codeql-scan.yml", lambda document: document["jobs"]["analyze"].update({"if": True}))
        self.assert_rejected("analyze has an unapproved caller condition")

    def test_reusable_job_cannot_gain_a_schedule(self):
        filename = "parity.yml" if (self.workflows / "parity.yml").is_file() else "codeql-scan.yml"
        self.change(filename, lambda document: document["on"].update(schedule=[{"cron": "0 4 * * *"}]))
        self.assert_rejected(f"{filename}: unapproved event configuration")

    def test_path_filters_are_rejected(self):
        self.change("validate.yml", lambda document: document["on"]["pull_request"].update(
            {"paths-ignore": ["docs/**"]}))
        self.assert_rejected("validate.yml: unapproved event configuration")

    def test_draft_skips_are_rejected(self):
        self.change("validate.yml", lambda document: document["jobs"]["parity"].update(
            {"if": document["jobs"]["parity"]["if"].replace(" }}", " && !github.event.pull_request.draft }}")}))
        self.assert_rejected("parity has an unapproved gate condition")

    def test_codeql_enabled_check_cannot_be_removed(self):
        self.change("validate.yml", lambda document: document["jobs"].pop("codeql-enabled"))
        self.assert_rejected("required jobs missing: codeql-enabled")

    def test_duplicate_yaml_keys_are_rejected(self):
        path = self.workflows / "release.yml"
        with path.open("a", encoding="utf-8") as target:
            target.write("\njobs: {}\n")
        self.assert_rejected("release.yml: invalid YAML or duplicate key")


    def test_ha_rules_inventory_cannot_be_removed_from_preflight(self):
        self.change(
            "workflow-lint.yml",
            lambda document: self.replace_command(
                document["jobs"]["workflow-lint"]["steps"][2], "--mode inventory"
            ),
        )
        self.assert_rejected("preflight must execute the repository workflow gate checker and its controls")

    def test_ha_strict_coverage_cannot_be_replaced_with_diagnostics(self):
        self.change(
            "validate.yml",
            lambda document: self.replace_command(document["jobs"]["tests-ha"]["steps"][-2], " --enforce", ""),
        )
        self.assert_rejected("tests-ha missing mandatory enforced coverage")

    def test_ha_strict_typing_cannot_be_replaced_with_diagnostics(self):
        self.change(
            "validate.yml",
            lambda document: self.replace_command(document["jobs"]["tests-ha"]["steps"][-1], " --enforce", ""),
        )
        self.assert_rejected("tests-ha missing mandatory enforced typing")

    def test_card_test_glob_cannot_be_narrowed(self):
        self.change(
            "validate.yml",
            lambda document: self.replace_command(
                document["jobs"]["tests-card"]["steps"][-1], "*.test.mjs", "one.test.mjs"
            ),
        )
        self.assert_rejected("tests-card missing mandatory command")

    def test_parity_cannot_remove_a_site(self):
        self.change(
            "parity.yml", lambda document: document["jobs"]["stock"]["strategy"]["matrix"]["site"].pop()
        )
        self.assert_rejected("stock must run every reviewed matrix entry")

    def test_stock_cannot_turn_current_product_failure_into_a_report_only_result(self):
        self.change(
            "parity.yml",
            lambda document: next(
                step for step in document["jobs"]["stock"]["steps"] if step.get("name") == "Gate on the current product"
            ).update(run="echo report only"),
        )
        self.assert_rejected("stock must run the mandatory current-product parity suite and propagate failures")

    def test_codeql_cannot_skip_analysis_inside_a_successful_job(self):
        self.change("codeql-scan.yml", lambda document: document["jobs"]["analyze"]["steps"][2].update({"if": False}))
        self.assert_rejected("analyze must initialize and run every mandatory CodeQL scan")

    def test_proof_cannot_drop_dependency(self):
        self.change("validate.yml", lambda document: document["jobs"]["release-proof"]["needs"].remove("parity"))
        self.assert_rejected("release-proof must require every Validate job")

    def test_release_cannot_skip_evidence(self):
        self.change("release.yml", lambda document: document["jobs"]["release"]["needs"].remove("evidence"))
        self.assert_rejected("release must directly need preflight and evidence")

    def test_release_rules_must_stay_strict(self):
        self.change(
            "release.yml",
            lambda document: self.replace_command(
                document["jobs"]["evidence"]["steps"][-1], "--mode inventory", "--mode audit"
            ),
        )
        self.assert_rejected("evidence has an unapproved release check")

    def test_release_readiness_must_consume_the_checkout_commit(self):
        self.change(
            "release.yml",
            lambda document: self.replace_command(
                document["jobs"]["evidence"]["steps"][-1], ' --validate-sha "$commit"'
            ),
        )
        self.assert_rejected("evidence has an unapproved release check")

    def test_release_evidence_must_verify_that_checkout_matches_event_commit(self):
        self.change(
            "release.yml",
            lambda document: self.replace_command(
                document["jobs"]["evidence"]["steps"][-1],
                'test "$commit" = "$(git rev-parse --verify "$GITHUB_SHA^{commit}")"\n',
            ),
        )
        self.assert_rejected("evidence has an unapproved release check")

    def test_release_evidence_cannot_be_replaced_with_an_echo(self):
        self.change(
            "release.yml",
            lambda document: document["jobs"]["evidence"]["steps"][-1].update(run="echo success"),
        )
        self.assert_rejected("evidence has an unapproved release check")

    def test_stock_cannot_remove_required_case_verification(self):
        self.change(
            "parity.yml",
            lambda document: next(
                step for step in document["jobs"]["stock"]["steps"]
                if step.get("name") == "Current product against native (gate)"
            ).update(run="exit 0"),
        )
        self.assert_rejected("stock must run the mandatory current-product parity suite and propagate failures")

    def test_merge_policy_cannot_drop_dependency_or_be_weakened(self):
        self.change("validate.yml", lambda document: document["jobs"]["merge-policy-v1"]["needs"].remove("parity"))
        self.assert_rejected("merge-policy-v1 must directly require every Validate gate")

    def test_pr_policy_cannot_drop_blocking_review_check(self):
        self.change("pr-policy.yml", lambda document: document["jobs"]["pr-policy"]["steps"].pop())
        self.assert_rejected("pr-policy has an unapproved structure")

    def test_floating_ubuntu_latest_runner_is_rejected(self):
        self.change("validate.yml", lambda document: document["jobs"]["lint"].update({"runs-on": "ubuntu-latest"}))
        self.assert_rejected("lint must pin runs-on: ubuntu-24.04")

    @staticmethod
    def replace_command(step, source, replacement=""):
        step["run"] = step["run"].replace(source, replacement)


def _load_quality_module(name: str, rel_path: str):
    path = Path(rel_path)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RequiredCaseTests(unittest.TestCase):
    def test_required_case_gate_rejects_missing_duplicate_and_unsuccessful_cases(self):
        """The exact CLI used by CI must reject missing, skipped, failed, duplicate, and unsafe XML cases."""
        required_cases = _load_quality_module("required_cases", "tools/quality/required_cases.py")
        suites = required_cases.SUITES
        self.assertGreaterEqual(len(suites["ha"]), 8)
        self.assertGreaterEqual(len(suites["api"]), 158)
        self.assertGreaterEqual(len(suites["parity"]), 85)

        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "report.xml"
            for suite, inventory in suites.items():
                cases = [f'<testcase classname="{module}" name="{test}"/>' for module, test in sorted(inventory)]
                unlisted_skip = cases + ['<testcase classname="test_other" name="test_extra"><skipped/></testcase>']
                for label, contents, success in (
                    ("complete", cases, True),
                    ("missing", cases[:-1], False),
                    ("duplicate", cases + [cases[0]], False),
                    ("skipped", cases[:-1] + [cases[-1][:-2] + "><skipped/></testcase>"], False),
                    ("unlisted skipped", unlisted_skip, suite == "parity"),
                    ("failed", cases[:-1] + [cases[-1][:-2] + "><failure/></testcase>"], False),
                    ("error", cases[:-1] + [cases[-1][:-2] + "><error/></testcase>"], False),
                    ("wrong module", [case.replace('classname="', 'classname="other_') for case in cases], False),
                    ("empty", [], False),
                ):
                    with self.subTest(suite=suite, scenario=label):
                        path.write_text("<testsuites><testsuite>" + "".join(contents) + "</testsuite></testsuites>",
                                        encoding="utf-8")
                        result = subprocess.run(
                            [sys.executable, "tools/quality/required_cases.py", suite, str(path)],
                            capture_output=True, text=True, check=False,
                        )
                        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
            path.write_text("<!DOCTYPE testsuite><testsuite/>", encoding="utf-8")
            unsafe = subprocess.run(
                [sys.executable, "tools/quality/required_cases.py", "ha", str(path)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(unsafe.returncode, 0)


class CoverageGateTests(unittest.TestCase):
    def test_per_module_combined_statements_and_branches_must_exceed_95(self):
        ha_toolchain = _load_quality_module("ha_toolchain", "tools/quality/ha_toolchain.py")
        root = Path.cwd().resolve()
        config_flow = (root / "custom_components/nightscout_extended/config_flow.py").as_posix()
        other = (root / "custom_components/nightscout_extended/api.py").as_posix()
        sources = [
            "custom_components/nightscout_extended/api.py",
            "custom_components/nightscout_extended/config_flow.py",
        ]

        def make_report(api_covered_branches: int):
            return {
                "meta": {"branch_coverage": True},
                "totals": {
                    "num_statements": 110,
                    "covered_lines": 109,
                    "num_branches": 100,
                    "covered_branches": api_covered_branches,
                },
                "files": {
                    config_flow: {
                        "summary": {"num_statements": 10, "covered_lines": 10, "num_branches": 0,
                                    "covered_branches": 0},
                        "missing_lines": [],
                        "missing_branches": [],
                    },
                    other: {
                        "summary": {"num_statements": 100, "covered_lines": 99, "num_branches": 100,
                                    "covered_branches": api_covered_branches},
                        "missing_lines": [1],
                        "missing_branches": [],
                    },
                },
            }

        # 99/100 statements (99%) but 99+91=190/200 statements+branches (95.0%, NOT >95%) must fail!
        self.assertFalse(ha_toolchain.print_coverage_results(make_report(91), sources))
        # 99+92=191/200 (95.5% > 95%) must pass!
        self.assertTrue(ha_toolchain.print_coverage_results(make_report(92), sources))


class ReleaseEvidenceTests(unittest.TestCase):
    SHA = "a" * 40
    REPOSITORY_ID = 1337
    JOBS = [
        "preflight / workflow-lint", "hassfest", "hacs", "tests", "tests-card", "tests-ha",
        "lint", "dependency-review", "codeql-enabled", "merge-policy-v1", "release-proof",
        "codeql / Analyze (python)", "codeql / Analyze (javascript-typescript)", "codeql / Analyze (actions)",
        "parity / stock (mgdl-default)", "parity / stock (mgdl-custom)", "parity / stock (mmol-custom)",
    ]

    def run_record(self, **changes):
        return {
            "id": 45, "run_attempt": 2, "run_number": 22, "path": ".github/workflows/validate.yml@main",
            "repository": {"id": self.REPOSITORY_ID}, "head_repository": {"id": self.REPOSITORY_ID},
            "head_sha": self.SHA, "head_branch": "main", "event": "push",
            "status": "completed", "conclusion": "success", **changes,
        }

    def jobs(self, **changes):
        return [
            {
                "name": name, "run_id": 45, "head_sha": self.SHA,
                "status": "completed", "conclusion": "success", **changes,
            }
            for name in self.JOBS
        ]

    def verify(self, runs, jobs):
        return verify_release_validation(runs, lambda run_id, attempt: jobs, self.REPOSITORY_ID, self.SHA)

    def test_exact_push_and_dispatch_from_main_are_accepted(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assertEqual(self.verify([self.run_record(event=event)], self.jobs()), (45, 2))

    def test_release_run_is_looked_up_by_its_own_attempt(self):
        def jobs_for_attempt(run_id, attempt):
            return self.jobs() if (run_id, attempt) == (45, 2) else []

        self.assertEqual(
            verify_release_validation([self.run_record()], jobs_for_attempt, self.REPOSITORY_ID, self.SHA),
            (45, 2),
        )

    def test_no_eligible_run_fails_closed(self):
        for changes in (
            {"head_sha": "b" * 40},
            {"path": ".github/workflows/impostor.yml@main"},
            {"path": ".github/workflows/validate.yml@refs/tags/main"},
            {"event": "pull_request_target"},
            {"event": "pull_request"},
            {"event": "schedule"},
            {"event": "workflow_dispatch", "head_branch": "another-branch"},
            {"repository": {"id": 99}},
            {"head_repository": {"id": 99}},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "no trusted Validate"):
                self.verify([self.run_record(**changes)], self.jobs())

    def test_old_green_cannot_override_newer_failed_or_pending_run(self):
        for status, conclusion in (("completed", "failure"), ("in_progress", None)):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "latest trusted Validate"):
                self.verify(
                    [self.run_record(), self.run_record(id=46, run_number=23, status=status, conclusion=conclusion)],
                    self.jobs(),
                )

    def test_attempt_with_missing_or_skipped_job_is_rejected(self):
        for missing in (
            "merge-policy-v1", "release-proof", "tests-ha", "parity / stock (mmol-custom)", "codeql / Analyze (actions)"
        ):
            for skip in (False, True):
                with self.subTest(job=missing, skip=skip), self.assertRaisesRegex(ValueError, "job evidence"):
                    jobs = [job for job in self.jobs() if job["name"] != missing]
                    if skip:
                        jobs.append({
                            **next(job for job in self.jobs() if job["name"] == missing), "conclusion": "skipped"
                        })
                    self.verify([self.run_record()], jobs)

    def test_foreign_job_for_same_run_or_stale_commit_is_rejected(self):
        for changes in ({"run_id": 46}, {"head_sha": "b" * 40}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "job evidence"):
                self.verify([self.run_record()], self.jobs(**changes))

class ToolchainPinTests(unittest.TestCase):
    def test_tests_ha_pins_compatible_habluetooth_for_0_13_375(self):
        lines = [
            line.strip()
            for line in Path("tests_ha/requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn("pytest-homeassistant-custom-component==0.13.375", lines)
        habluetooth = [line for line in lines if line.startswith("habluetooth==")]
        self.assertEqual(len(habluetooth), 1, lines)
        major = int(habluetooth[0].split("==", 1)[1].split(".", 1)[0])
        self.assertLess(major, 10, f"habluetooth 10+ breaks mock_bluetooth_adapters in 0.13.375: {habluetooth[0]}")

    def test_dependabot_monitors_tools_quality_and_guards_habluetooth_major(self):
        config = yaml.safe_load(Path(".github/dependabot.yml").read_text(encoding="utf-8"))
        pip_entries = [entry for entry in config["updates"] if entry["package-ecosystem"] == "pip"]
        self.assertEqual(len(pip_entries), 1)
        pip = pip_entries[0]
        self.assertIn("/tools/quality", pip["directories"])
        ignores = {item["dependency-name"]: item.get("update-types", []) for item in pip.get("ignore", [])}
        self.assertEqual(ignores.get("habluetooth"), ["version-update:semver-major"])


if __name__ == "__main__":
    unittest.main()
