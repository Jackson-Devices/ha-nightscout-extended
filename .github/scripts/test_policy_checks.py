"""Negative controls for the exception register and pull request policy checks run in CI."""

from pathlib import Path
import unittest

from check_exception_register import check
from check_pr_policy import (
    DEFAULT_STOCK_DIGEST,
    PINNED_NIGHTSCOUT_COMMIT,
    REPO_ID,
    REQUIRED_HEADINGS,
    _python_test_ast_weakened,
    _required_cases_removed,
    changelog_errors,
    ci_evidence_errors,
    exception_register_errors,
    scope_errors,
    template_errors,
    test_diff_errors,
)

REPO = "Jackson-Devices/ha-nightscout-extended"
LINK = f"https://github.com/{REPO}/pull/1#issuecomment-7097425189"
DECISION = "The card shows the number at 39 and above 400 mg/dL."
HEAD = "a" * 40
COMMIT = PINNED_NIGHTSCOUT_COMMIT
DIGEST = DEFAULT_STOCK_DIGEST
RUN_URL = f"https://github.com/{REPO}/actions/runs/12345"


def register(**sections):
    base = {"approved": {}, "approved_opt_in": {}, "rejected": {}}
    base.update(sections)
    return base


def valid_pr_body(
    *,
    ticked=True,
    head_sha=HEAD,
    ac_lines=None,
    scope_lines=None,
    u6="No assertions weakened; no existing tests removed.",
    u8="No new exceptions.",
    commit=COMMIT,
    digest=DIGEST,
    dor2="| Simple alarms | `lib/plugins/simplealarms.js:1` | Exact strict comparisons |",
    verification_line=None,
    urule_override=None,
):
    mark = "x" if ticked else " "
    overrides = urule_override or {}
    urule_rows = []
    for n in range(1, 15):
        if n in overrides:
            urule_rows.append(overrides[n])
        elif n in (4, 5):
            urule_rows.append(f"- [{mark}] U-{n} Rule {n} verified in CI: {RUN_URL}")
        else:
            urule_rows.append(f"- [{mark}] U-{n} Rule {n} verified in CI.")
    urules = "\n".join(urule_rows)
    acs = ac_lines if ac_lines is not None else (
        f"- [{mark}] **AC-1** Stock parity verified — test: `.github/scripts/test_policy_checks.py`"
        f" (`test_valid_entry_passes`) — run: {RUN_URL}"
    )
    default_scope = "- `custom_components/nightscout_extended/`\n- `CHANGELOG.md`\n- `tests/`"
    scope = scope_lines if scope_lines is not None else default_scope
    ver = verification_line if verification_line is not None else f"| Validate | green | {RUN_URL} |"
    return "\n\n".join([
        "## Summary\nHarden medical-data validation gates and verify exact parity behavior.",
        f"## Parity reference (U-3)\n- Nightscout commit: `{commit}`\n- Stock image digest: `{digest}`",
        (
            "## Nightscout behaviour this PR reproduces (DoR-2)\n"
            "| Behaviour | Source | Rule |\n|---|---|---|\n"
            f"{dor2}"
        ),
        f"## Scope (U-7)\n{scope}",
        f"## Acceptance criteria\n{acs}",
        f"## Universal rules\n{urules}",
        f"## Changed test assertions (U-6)\n{u6}",
        f"## Exception register (U-8)\n{u8}",
        (
            f"## Verification at head `{head_sha}`\n"
            "| Check | Result | Run |\n|---|---|---|\n"
            f"{ver}"
        ),
    ])


class ExceptionRegisterTests(unittest.TestCase):
    def test_repository_register_passes(self):
        import json

        path = Path("tests_parity/exceptions.json")
        if path.exists():
            self.assertEqual(check(json.loads(path.read_text()), REPO), [])

    def test_valid_entry_passes(self):
        self.assertEqual(check(register(approved={"E-1d": {"decision": DECISION, "approval": LINK}}), REPO), [])

    def test_out_of_repository_approval_is_rejected(self):
        entry = {"decision": DECISION, "approval": "Owner direction in the work order oracle-dispatch.md"}
        self.assertTrue(any("approval must link" in e for e in check(register(approved={"E-1d": entry}), REPO)))

    def test_other_repository_comment_is_rejected(self):
        entry = {"decision": DECISION, "approval": "https://github.com/someone/else/pull/1#issuecomment-1"}
        self.assertTrue(any("approval must link" in e for e in check(register(approved={"E-1d": entry}), REPO)))

    def test_missing_decision_text_is_rejected(self):
        entry = {"decision": "", "approval": LINK}
        self.assertTrue(any("decision text" in e for e in check(register(approved={"E-1d": entry}), REPO)))

    def test_bare_string_entry_is_rejected(self):
        self.assertTrue(any("exactly" in e for e in check(register(approved={"E-1d": LINK}), REPO)))

    def test_duplicate_across_sections_is_rejected(self):
        entry = {"decision": DECISION, "approval": LINK}
        found = check(register(approved={"E-1d": entry}, rejected={"E-1d": entry}), REPO)
        self.assertTrue(any("also listed" in e for e in found))

    def test_bad_id_and_unknown_section_are_rejected(self):
        found = check({**register(approved={"exception": {"decision": DECISION, "approval": LINK}}), "extra": {}}, REPO)
        self.assertTrue(any("ID must" in e for e in found) and any("unknown sections" in e for e in found))


class PullRequestPolicyTests(unittest.TestCase):
    def test_valid_ready_pr_body_passes(self):
        body = valid_pr_body(
            ac_lines=(
                "- [x] **AC-1** Verify `alarm.py` and exception register — test: "
                f"`.github/scripts/test_policy_checks.py::test_valid_entry_passes` — run: {RUN_URL}"
            ),
        )
        self.assertEqual(template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd()), [])

    def test_issue_21_filler_adverse_fixtures_are_rejected(self):
        for ac in ("x", "- [ ] AC-1 . test_nonexistent", "- [x] AC-1 . test_nonexistent"):
            body = "\n\n".join(
                h + "\n" + (ac if h == "## Acceptance criteria" else "x") for h in REQUIRED_HEADINGS
            )
            errors = template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd())
            self.assertTrue(errors, f"expected failure for adverse fixture {ac!r}")

    def test_nonexistent_test_symbol_is_rejected(self):
        body = valid_pr_body(
            ac_lines=f"- [x] **AC-1** Claims bogus test — test: `test_this_symbol_does_not_exist_anywhere` — {RUN_URL}",
        )
        errors = template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd())
        self.assertTrue(any("nonexistent test reference" in e for e in errors), errors)

    def test_non_test_path_under_tests_ha_is_not_treated_as_missing_test(self):
        body = valid_pr_body(
            ac_lines=(
                "- [x] **AC-1** Pin `tests_ha/requirements.txt` — test: "
                f"`.github/scripts/test_policy_checks.py::test_valid_entry_passes` — run: {RUN_URL}"
            ),
        )
        self.assertEqual(template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd()), [])

    def test_nonsequential_ac_numbers_are_rejected(self):
        body = valid_pr_body(
            ac_lines="\n".join([
                f"- [x] **AC-1** First — test: `test_valid_entry_passes` — {RUN_URL}",
                f"- [x] **AC-3** Skipped two — test: `test_valid_entry_passes` — {RUN_URL}",
            ]),
        )
        errors = template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd())
        self.assertTrue(any("sequential" in e for e in errors), errors)

    def test_unticked_acs_and_urules_allowed_on_draft_but_blocked_on_ready(self):
        body = valid_pr_body(
            ticked=False,
            ac_lines="- [ ] **AC-1** Draft in progress — test: `test_valid_entry_passes`",
            verification_line="| Validate | pending | pending |",
        )
        self.assertEqual(template_errors(body, is_draft=True, head_sha="c" * 40, root=Path.cwd()), [])
        ready_errors = template_errors(body, is_draft=False, head_sha="c" * 40, root=Path.cwd())
        self.assertTrue(any("unticked acceptance criterion" in e for e in ready_errors), ready_errors)
        self.assertTrue(any("unticked universal rules" in e for e in ready_errors), ready_errors)
        self.assertTrue(any("current head SHA" in e for e in ready_errors), ready_errors)

    def test_missing_or_wrong_parity_sha_or_digest_is_rejected(self):
        body = valid_pr_body().replace(DIGEST, "latest")
        errors = template_errors(body, is_draft=False, head_sha=HEAD)
        self.assertTrue(any("Parity reference" in e for e in errors), errors)

        wrong_sha = valid_pr_body(commit="f" * 40)
        errors = template_errors(wrong_sha, is_draft=False, head_sha=HEAD, root=Path.cwd())
        self.assertTrue(any("pinned Nightscout commit" in e for e in errors), errors)

        wrong_digest = valid_pr_body(digest="sha256:" + "0" * 64)
        errors = template_errors(wrong_digest, is_draft=False, head_sha=HEAD, root=Path.cwd())
        self.assertTrue(any("stock image digest" in e for e in errors), errors)

    def test_uncited_dor2_prose_is_rejected(self):
        body = valid_pr_body(dor2="| Something | Matches the Swagger schema | Looks good |")
        errors = template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd())
        self.assertTrue(any("DoR-2" in e for e in errors), errors)

        boundary = valid_pr_body(dor2="| Local storage | N/A — Home Assistant boundary | Fail closed |")
        self.assertEqual(template_errors(boundary, is_draft=False, head_sha=HEAD, root=Path.cwd()), [])

    def test_u9_rejects_local_or_pending_evidence_on_ready_pr(self):
        cases = (
            (
                "ac-local",
                valid_pr_body(
                    ac_lines="- [x] **AC-1** Done — test: `test_valid_entry_passes` — run: verified locally"
                ),
            ),
            ("u4-missing-url", valid_pr_body(urule_override={4: "- [x] U-4 Parity oracle green locally."})),
            ("u5-pending", valid_pr_body(urule_override={5: f"- [x] U-5 Pending {RUN_URL}"})),
            ("ver-pending", valid_pr_body(verification_line="| Validate | Pending GitHub CI | Pending |")),
            ("ver-no-url", valid_pr_body(verification_line="| Validate | green | local check |")),
        )
        for label, body in cases:
            with self.subTest(label=label):
                errors = template_errors(body, is_draft=False, head_sha=HEAD, root=Path.cwd())
                self.assertTrue(any("U-9" in e for e in errors), errors)

    def test_ci_evidence_errors_verifies_head_sha_conclusion_and_validate_workflow(self):
        body = valid_pr_body()

        def ok_run(run_id):
            return {
                "id": int(run_id),
                "path": ".github/workflows/validate.yml@refs/pull/1/merge",
                "repository": {"id": REPO_ID},
                "head_sha": HEAD,
                "status": "completed",
                "conclusion": "success",
            }

        self.assertEqual(ci_evidence_errors(body, HEAD, ok_run), [])
        self.assertTrue(ci_evidence_errors(body, HEAD, lambda rid: {**ok_run(rid), "head_sha": "b" * 40}))
        self.assertTrue(ci_evidence_errors(body, HEAD, lambda rid: {**ok_run(rid), "conclusion": "failure"}))
        self.assertTrue(
            ci_evidence_errors(body, HEAD, lambda rid: {**ok_run(rid), "path": ".github/workflows/pr-policy.yml@main"})
        )
        self.assertTrue(ci_evidence_errors(body, HEAD, lambda rid: {**ok_run(rid), "repository": {"id": 999}}))

    def test_missing_or_comment_only_section_is_rejected(self):
        body = valid_pr_body().replace("## Exception register (U-8)", "")
        self.assertIn("missing section: ## Exception register (U-8)", template_errors(body))
        body2 = valid_pr_body().replace(
            "## Summary\nHarden medical-data validation gates and verify exact parity behavior.",
            "## Summary\n<!-- What changes -->",
        )
        self.assertTrue(any("empty section" in e and "Summary" in e for e in template_errors(body2)))

    def test_template_itself_is_not_accepted_unfilled(self):
        self.assertTrue(template_errors(Path(".github/pull_request_template.md").read_text()))

    def test_u7_scope_enforces_changed_files_and_rejects_wildcards(self):
        body = valid_pr_body(scope_lines="- `custom_components/nightscout_extended/api.py`\n- `CHANGELOG.md`")
        self.assertEqual(scope_errors(body, ["custom_components/nightscout_extended/api.py", "CHANGELOG.md"]), [])
        out = scope_errors(body, ["custom_components/nightscout_extended/unlisted.py", "CHANGELOG.md"])
        self.assertTrue(any("outside declared" in e for e in out), out)
        wildcard = valid_pr_body(scope_lines="- `*`")
        self.assertTrue(any("overly broad" in e for e in scope_errors(wildcard, ["CHANGELOG.md"])))

    def test_u7_rejects_mixing_product_and_governance_files(self):
        body = valid_pr_body(
            scope_lines=(
                "- `custom_components/nightscout_extended/api.py`\n"
                "- `.github/workflows/validate.yml`\n"
                "- `ruff.toml`\n"
                "- `tools/quality/required_cases.py`"
            )
        )
        # Product + required_cases.py IS allowed.
        self.assertEqual(
            scope_errors(body, ["custom_components/nightscout_extended/api.py", "tools/quality/required_cases.py"]),
            [],
        )
        # Product + workflow or ruff.toml is forbidden.
        for bad in (".github/workflows/validate.yml", "ruff.toml"):
            with self.subTest(bad=bad):
                errs = scope_errors(body, ["custom_components/nightscout_extended/api.py", bad])
                self.assertTrue(any("separation of duties" in e for e in errs), errs)

    def test_u14_changelog_requires_added_lines_and_card_version_match(self):
        self.assertTrue(changelog_errors(["custom_components/nightscout_extended/api.py"]))
        self.assertTrue(
            changelog_errors(
                ["custom_components/nightscout_extended/api.py", "CHANGELOG.md"],
                changelog_added_lines=["", "   "],
            )
        )
        self.assertEqual(
            changelog_errors(
                ["custom_components/nightscout_extended/api.py", "CHANGELOG.md"],
                changelog_added_lines=["- Fixed glucose alarm boundary check."],
                root=Path.cwd(),
            ),
            [],
        )
        self.assertEqual(
            changelog_errors(
                ["custom_components/nightscout_extended/www/nightscout-glucose-card.js", "CHANGELOG.md"],
                changelog_added_lines=["- Updated card."],
                root=Path.cwd(),
            ),
            [],
        )
        self.assertEqual(changelog_errors(["tests_parity/conftest.py", ".github/workflows/parity.yml"]), [])

    def test_u6_rejects_added_skips_and_unjustified_removed_assertions(self):
        skip_diff = "\n".join([
            "--- a/tests/test_api_read_modes.py",
            "+++ b/tests/test_api_read_modes.py",
            "@@ -1,0 +1,1 @@",
            "+@pytest.mark.skip(reason='flaky')",
        ])
        errors = test_diff_errors(valid_pr_body(), skip_diff)
        self.assertTrue(any("skip/xfail" in e for e in errors), errors)

        # Legacy-only capability skip inside tests_parity is allowed.
        legacy_skip_diff = "\n".join([
            "--- a/tests_parity/test_stock_parity.py",
            "+++ b/tests_parity/test_stock_parity.py",
            "@@ -1,0 +1,1 @@",
            "+    if os.environ.get('PARITY_SUBJECT') == 'legacy': pytest.skip('legacy lacks feature')",
        ])
        self.assertEqual(test_diff_errors(valid_pr_body(), legacy_skip_diff), [])

        removed_assert_diff = "\n".join([
            "--- a/tests/test_api_read_modes.py",
            "+++ b/tests/test_api_read_modes.py",
            "@@ -10,1 +10,1 @@",
            "-    assert parsed.direction == 'Flat'",
            "+    assert parsed.direction == 'flat'",
        ])
        self.assertTrue(test_diff_errors(valid_pr_body(u6="N/A"), removed_assert_diff))
        justified = valid_pr_body(
            u6="| `tests/test_api_read_modes.py` | Old case-folded | Raw stock direction | AC-1 |"
        )
        self.assertEqual(test_diff_errors(justified, removed_assert_diff), [])

        # Citing nonexistent AC-99 in U-6 must fail.
        bad_ac = valid_pr_body(
            u6="| `tests/test_api_read_modes.py` | Old case-folded | Raw stock direction | AC-99 |"
        )
        errs = test_diff_errors(bad_ac, removed_assert_diff)
        self.assertTrue(any("AC-99" in e for e in errs), errs)

    def test_u6_catches_deleted_test_file_and_js_skip_options(self):
        deleted_diff = "\n".join([
            "diff --git a/tests/test_deleted.py b/tests/test_deleted.py",
            "--- a/tests/test_deleted.py",
            "+++ /dev/null",
            "@@ -1,2 +0,0 @@",
            "-def test_removed():",
            "-    assert True",
        ])
        errs = test_diff_errors(valid_pr_body(u6="None"), deleted_diff)
        self.assertTrue(any("tests/test_deleted.py" in e for e in errs), errs)

        js_skip_diff = "\n".join([
            "diff --git a/tests_js/card.test.mjs b/tests_js/card.test.mjs",
            "--- a/tests_js/card.test.mjs",
            "+++ b/tests_js/card.test.mjs",
            "@@ -1,0 +1,1 @@",
            '+test("x", { skip: true }, () => {});',
        ])
        errs = test_diff_errors(valid_pr_body(), js_skip_diff)
        self.assertTrue(any("skip/xfail" in e for e in errs), errs)

    def test_u6_ast_allows_signature_fixture_add_and_catches_removed_raises(self):
        old_src = "def test_a(hass):\n    with pytest.raises(ValueError):\n        do_x()\n    assert True\n"
        sig_only = "def test_a(hass, freezer):\n    with pytest.raises(ValueError):\n        do_x()\n    assert True\n"
        removed_raises = "def test_a(hass):\n    assert True\n"
        self.assertFalse(_python_test_ast_weakened(old_src, sig_only))
        self.assertTrue(_python_test_ast_weakened(old_src, removed_raises))

    def test_u6_monotonic_required_cases_rejects_removal(self):
        old_rc = 'SUITES = {"api": {("m", "test_a"), ("m", "test_b")}, "ha": set(), "parity": set()}\n'
        added_rc = (
            'SUITES = {"api": {("m", "test_a"), ("m", "test_b"), ("m", "test_c")}, "ha": set(), "parity": set()}\n'
        )
        removed_rc = 'SUITES = {"api": {("m", "test_a")}, "ha": set(), "parity": set()}\n'
        self.assertFalse(_required_cases_removed(old_rc, added_rc))
        self.assertTrue(_required_cases_removed(old_rc, removed_rc))

    def test_u6_ast_skip_detector_guards_and_rejections(self):
        from check_pr_policy import _python_skip_violations

        self.assertEqual(_python_skip_violations("tests/test_x.py", 'S = "@pytest.mark.skip"\n'), [])
        self.assertTrue(_python_skip_violations("tests/test_x.py", "@pytest.mark.skip\ndef test_a(): pass\n"))
        self.assertTrue(_python_skip_violations("tests/test_x.py", "def test_a(): pytest.skip('no')\n"))
        self.assertTrue(
            _python_skip_violations(
                "tests_parity/test_x.py", "def test_a():\n    if True:\n        pytest.skip('legacy')\n"
            )
        )
        self.assertEqual(
            _python_skip_violations(
                "tests_parity/test_x.py",
                "def test_a():\n    if os.environ.get('PARITY_SUBJECT') == 'legacy':\n        pytest.skip('x')\n",
            ),
            [],
        )
        self.assertEqual(
            _python_skip_violations(
                "tests_parity/test_x.py",
                "def test_a(stock):\n    if stock.profile != 'mgdl-default':\n        pytest.skip('default only')\n",
            ),
            [],
        )

    def test_u8_exception_register_change_requires_documentation(self):
        body = valid_pr_body(u8="No new exceptions.")
        self.assertTrue(exception_register_errors(body, ["tests_parity/exceptions.json"]))
        body_ok = valid_pr_body(u8="| E-1d | Stock shows 39 | Owner approved link | https://github.com/... |")
        self.assertEqual(exception_register_errors(body_ok, ["tests_parity/exceptions.json"], root=Path.cwd()), [])


if __name__ == "__main__":
    unittest.main()
