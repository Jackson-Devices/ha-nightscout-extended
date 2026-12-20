"""Regression controls for the fork's quality inventory and readiness checker."""

import copy
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_ha_rules


ROOT = Path(__file__).resolve().parents[2]
CHECKER = Path(__file__).with_name("check_ha_rules.py")
INTEGRATION = Path("custom_components/nightscout_extended")
INVENTORY = Path("docs/quality/ha-rules.json")
OFFICIAL = INVENTORY.with_name("ha-official-rules.json")


class QualityGateTests(unittest.TestCase):
    """Run the real command against isolated copies of its inputs."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / INVENTORY
        data = json.loads((ROOT / INVENTORY).read_text(encoding="utf-8"))
        self.data = data
        sources = {INVENTORY, OFFICIAL}
        sources.update(
            file.relative_to(ROOT) for file in (ROOT / INTEGRATION).rglob("*")
            if file.suffix in {".py", ".json", ".yaml", ".yml", ".js"}
        )
        sources.update(Path(ref["path"]) for rule in data["rules"] for ref in rule["evidence"])
        for source in sources:
            destination = self.root / source
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, destination)

        # Mutations exercise individual rules against a synthetic, unreviewed baseline.
        # A real exemption binds every integration source file, including unrelated mutations.
        for rule in self.data["rules"]:
            if rule["status"] in {"reviewed", "exempt"}:
                rule["status"] = "manual"
                del rule["review"]
        self.write_inventory()

    def run_gate(self, mode="inventory", *args):
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--root", str(self.root), "--mode", mode, *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def write_inventory(self):
        self.inventory.write_text(json.dumps(self.data), encoding="utf-8")

    def automate_rule(self, name, evidence):
        rule = next(item for item in self.data["rules"] if item["id"] == name)
        rule["status"] = "automated"
        rule["evidence"] = [
            {"path": (INTEGRATION / source).as_posix(), "anchor": anchor}
            for source, anchor in evidence
        ]
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def set_up_parallel_updates_proof(self):
        # Isolate this verifier when mutating platform routing shared by both rules.
        shared = next(item for item in self.data["rules"] if item["id"] == "common-modules")
        shared["status"] = "open"
        self.automate_rule(
            "parallel-updates",
            (
                ("__init__.py", "async_forward_entry_setups"),
                ("calendar.py", "async def async_setup_entry("),
                ("sensor.py", "async def async_setup_entry("),
            ),
        )

    def outstanding_count(self, *, measured_verified=False):
        unresolved = {"manual", "open"}
        if not measured_verified:
            unresolved.add("measured")
        return sum(rule["status"] in unresolved for rule in self.data["rules"])

    def replace(self, source, original, modified):
        path = self.root / source
        text = path.read_text(encoding="utf-8")
        self.assertIn(original, text)
        path.write_text(text.replace(original, modified, 1), encoding="utf-8")

    def test_valid_inventory_and_blocked_readiness_are_distinct(self):
        # Validate the committed owner decisions and their exact source digests.
        shutil.copyfile(ROOT / INVENTORY, self.inventory)
        inventory = self.run_gate()
        readiness = self.run_gate("readiness")
        self.assertEqual(inventory.returncode, 0, inventory.stderr)
        self.assertEqual(readiness.returncode, 1, readiness.stderr)
        self.assertIn("Platinum: 3 rules", readiness.stdout)
        self.assertIn("strict-typing", readiness.stdout)

    def test_missing_duplicate_unknown_and_wrong_tier(self):
        for error in ("missing", "duplicate", "unknown", "tier"):
            with self.subTest(error=error):
                original = copy.deepcopy(self.data["rules"])
                rule = self.data["rules"][0]
                if error == "missing":
                    self.data["rules"].pop(0)
                if error == "duplicate":
                    self.data["rules"].append(rule)
                if error == "unknown":
                    rule["id"] = "invented-official-rule"
                if error == "tier":
                    rule["tier"] = "gold"
                self.write_inventory()
                result = self.run_gate()
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(error, result.stderr)
                self.data["rules"] = original

    def test_duplicate_json_key(self):
        raw = self.inventory.read_text(encoding="utf-8")
        self.inventory.write_text('{"schema": 1,' + raw[1:], encoding="utf-8")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("duplicate JSON key", result.stderr)

    def test_missing_evidence_anchor(self):
        self.data["rules"][0]["evidence"][0]["anchor"] = "THIS_ANCHOR_IS_ABSENT"
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("evidence anchor", result.stderr)

    def test_exemption_cannot_be_self_approved(self):
        rule = next(item for item in self.data["rules"] if item["id"] == "docs-conditions")
        rule["status"] = "exempt"
        rule["review"] = {"url": "https://example.invalid/approval"}
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid review fields", result.stderr)

    def test_dependency_exemption_scopes_still_require_owner_decisions(self):
        for name in ("dependency-transparency", "async-dependency"):
            with self.subTest(rule=name):
                result = self.run_gate("inventory", "--review-scope", name)
                self.assertEqual(result.returncode, 0, result.stderr)
                scope = json.loads(result.stdout)["exempt"]
                self.assertEqual(scope["rule"], name)
                self.assertEqual(scope["decision"], "exempt")
                self.assertIn((INTEGRATION / "manifest.json").as_posix(), scope["source_sha256"])
                rule = next(item for item in self.data["rules"] if item["id"] == name)
                status = rule["status"]
                rule.update(status="exempt", review=scope)
                self.write_inventory()
                result = self.run_gate()
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(f"{name}: invalid review fields", result.stderr)
                rule["status"] = status
                del rule["review"]
                self.write_inventory()

    def test_brands_has_no_exemption_scope(self):
        result = self.run_gate("inventory", "--review-scope", "brands")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("exempt", json.loads(result.stdout))

    def reviewed_rule(self, name, status):
        rule = next(item for item in self.data["rules"] if item["id"] == name)
        scope_result = self.run_gate("inventory", "--review-scope", name)
        self.assertEqual(scope_result.returncode, 0, scope_result.stderr)
        scope = json.loads(scope_result.stdout)
        rule["status"] = status
        rule["review"] = {
            **scope[status],
            "reviewer": "synthetic-reviewer",
            "url": "https://github.com/Jackson-Devices/ha-nightscout-extended/pull/999999#pullrequestreview-999999",
            "rationale": f"Synthetic fixture records focused review for {name} against the cited source.",
        }
        return rule

    def test_reviewed_evidence_and_eligible_exemption_count_for_readiness(self):
        unresolved = self.outstanding_count()
        self.reviewed_rule("docs-high-level-description", "reviewed")
        self.reviewed_rule("docs-conditions", "exempt")
        self.write_inventory()
        result = self.run_gate("readiness")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("1 reviewed | 1 exempt", result.stdout)
        self.assertIn(f"blocked by {unresolved - 2} rules", result.stdout)

    def test_stale_review_is_rejected_even_when_source_anchor_survives(self):
        self.reviewed_rule("docs-high-level-description", "reviewed")
        self.write_inventory()
        with (self.root / "README.md").open("a", encoding="utf-8") as source:
            source.write("\nA newer documentation revision.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("stale or incomplete source digest", result.stderr)

    def test_exemption_scope_rejects_new_platform_source(self):
        self.reviewed_rule("docs-conditions", "exempt")
        self.write_inventory()
        (self.root / INTEGRATION / "condition.py").write_text("# New source after owner review\n", encoding="utf-8")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("stale or incomplete source digest", result.stderr)

    def test_exemption_scope_ignores_unrelated_bugfix_but_rejects_entry_change(self):
        self.reviewed_rule("docs-conditions", "exempt")
        self.write_inventory()
        with (self.root / INTEGRATION / "api.py").open("a", encoding="utf-8") as source:
            source.write("\n# Unrelated bugfix\n")
        self.assertEqual(self.run_gate().returncode, 0)
        with (self.root / INTEGRATION / "__init__.py").open("a", encoding="utf-8") as source:
            source.write("\n# Entry change\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("stale or incomplete source digest", result.stderr)

    def test_docs_conditions_ast_verifier_rejects_hooks_imports_and_modules(self):
        self.reviewed_rule("docs-conditions", "exempt")
        self.write_inventory()
        api_path = self.root / INTEGRATION / "api.py"
        original_api = api_path.read_text(encoding="utf-8")

        api_path.write_text(
            original_api + "\n\nasync def async_get_conditions(hass, device_id):\n    return []\n",
            encoding="utf-8",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(
            "docs-conditions: api.py defines Home Assistant condition hook async_get_conditions",
            result.stderr,
        )

        api_path.write_text(
            original_api + "\n\nfrom homeassistant.helpers import condition\n",
            encoding="utf-8",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("docs-conditions: api.py imports Home Assistant condition helpers", result.stderr)

        api_path.write_text(original_api, encoding="utf-8")
        (self.root / INTEGRATION / "condition.py").write_text("X = 1\n", encoding="utf-8")
        self.reviewed_rule("docs-conditions", "exempt")
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("docs-conditions: integration defines condition module condition.py", result.stderr)

    def test_inventory_mode_supports_validate_sha(self):
        sha = "c" * 40
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(check_ha_rules, "confirm_validate") as validate,
        ):
            status = check_ha_rules.main(["--mode", "inventory", "--root", str(self.root), "--validate-sha", sha])
        validate.assert_called_once_with(self.root.resolve(), sha)
        self.assertEqual(status, 0)
        self.assertIn("1 measured verified | 0 measured unverified", output.getvalue())

    def test_review_rule_pin_mapping_and_provenance_are_bound(self):
        for field, value, message in (
            ("rule", "docs-known-limitations", "review rule"),
            ("decision", "exempt", "review decision"),
            ("pin", "0" * 64, "canonical pin"),
            ("mapping_sha256", "0" * 64, "review mapping"),
            ("url", "https://github.com/elsewhere/ha-nightscout-extended/pull/3#pullrequestreview-123", "review URL"),
        ):
            with self.subTest(field=field):
                rule = self.reviewed_rule("docs-high-level-description", "reviewed")
                rule["review"][field] = value
                self.write_inventory()
                result = self.run_gate()
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                rule["status"] = "manual"
                del rule["review"]
                self.write_inventory()

    def test_measured_rules_cannot_be_discharged_by_manual_review(self):
        rule = next(item for item in self.data["rules"] if item["id"] == "strict-typing")
        rule["status"] = "reviewed"
        rule["review"] = {}
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires executable proof", result.stderr)

    def test_measured_rules_remain_unverified_until_native_validate_proof(self):
        result = self.run_gate("readiness")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("1 measured unverified", result.stdout)
        self.assertIn(f"blocked by {self.outstanding_count()} rules", result.stdout)
        sha = "b" * 40
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(check_ha_rules, "confirm_validate") as validate,
        ):
            status = check_ha_rules.main(["--mode", "readiness", "--root", str(self.root), "--validate-sha", sha])
        validate.assert_called_once_with(self.root.resolve(), sha)
        self.assertEqual(status, 1)
        self.assertIn("1 measured verified | 0 measured unverified", output.getvalue())
        self.assertIn(f"blocked by {self.outstanding_count(measured_verified=True)} rules", output.getvalue())

    def test_validate_requires_clean_matching_checkout_and_both_native_gates(self):
        sha = "b" * 40
        ok = subprocess.CompletedProcess([], 0, "", "")
        checked_out = subprocess.CompletedProcess([], 0, sha + "\n", "")
        failed = subprocess.CompletedProcess([], 1, "", "")
        for stages, error, calls in (
            ([subprocess.CompletedProcess([], 0, "a" * 40, "")], "checkout commit", 1),
            ([checked_out, subprocess.CompletedProcess([], 0, " M README.md", "")], "clean checkout", 2),
            ([checked_out, ok, failed], "enforcement", 3),
            ([checked_out, ok, ok, failed], "Validate evidence", 4),
            ([checked_out, ok, ok, ok], None, 4),
        ):
            with self.subTest(error=error), patch.object(check_ha_rules.subprocess, "run", side_effect=stages) as run:
                if error:
                    with self.assertRaisesRegex(check_ha_rules.InvalidInventory, error):
                        check_ha_rules.confirm_validate(self.root, sha)
                else:
                    check_ha_rules.confirm_validate(self.root, sha)
                self.assertEqual(run.call_count, calls)
                if calls == 4:
                    self.assertEqual(run.call_args.args[0][-2:], ["--release-sha", sha])

    def test_automation_without_checker_is_rejected(self):
        rule = next(item for item in self.data["rules"] if item["id"] == "docs-known-limitations")
        rule["status"] = "automated"
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("no implemented verifier", result.stderr)

    def test_moving_registration_into_entry_setup_breaks_the_proof(self):
        path = self.root / INTEGRATION / "__init__.py"
        content = path.read_text(encoding="utf-8")
        start = content.index("    hass.services.async_register(")
        end = content.index("    await async_register_card", start)
        setup = content.index("    client = _create_client(hass, entry)", end)
        content = content[:setup] + content[start:end] + content[setup:]
        path.write_text(content[:start] + content[end:], encoding="utf-8")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("action-setup", result.stderr)

    def test_session_constructor_replacing_injected_session_breaks_the_proof(self):
        self.replace(INTEGRATION / "api.py", "self._session = session", "self._session = aiohttp.ClientSession()")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("inject-websession", result.stderr)

    def test_shared_entity_bypassed_in_platform_setup_breaks_the_proof(self):
        self.automate_rule(
            "common-modules",
            (
                ("__init__.py", "async_forward_entry_setups"),
                ("calendar.py", "class NightscoutTreatmentsCalendar("),
                ("coordinator.py", "class NightscoutCoordinator("),
                ("entity.py", "class NightscoutEntity("),
                ("sensor.py", "class NightscoutSensor("),
            ),
        )
        path = self.root / INTEGRATION / "calendar.py"
        original = path.read_text(encoding="utf-8")
        path.write_text(
            original + "\n\nclass UnsharedCalendar(CalendarEntity):\n"
            "    def __init__(self, coordinator):\n"
            "        self.coordinator = coordinator\n",
            encoding="utf-8",
        )
        self.replace(path, "NightscoutTreatmentsCalendar(entry.runtime_data)", "UnsharedCalendar(entry.runtime_data)")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("common-modules:", result.stderr)
        self.assertIn("calendar.py must register", result.stderr)

    def test_parallel_updates_requires_an_explicit_zero_in_each_platform(self):
        self.set_up_parallel_updates_proof()
        for platform in ("calendar.py", "sensor.py"):
            path = self.root / INTEGRATION / platform
            original = path.read_text(encoding="utf-8")
            for replacement in ("", "PARALLEL_UPDATES = 1", "PARALLEL_UPDATES = False"):
                with self.subTest(platform=platform, replacement=replacement):
                    path.write_text(original, encoding="utf-8")
                    self.replace(path, "PARALLEL_UPDATES = 0", replacement)
                    result = self.run_gate()
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertIn("parallel-updates:", result.stderr)
                    self.assertIn(f"{platform} must declare PARALLEL_UPDATES = 0", result.stderr)
            path.write_text(original, encoding="utf-8")

    def test_parallel_updates_requires_a_reviewed_policy_for_new_platform(self):
        self.set_up_parallel_updates_proof()
        self.replace(
            INTEGRATION / "__init__.py",
            "Platform.CALENDAR, Platform.SENSOR",
            "Platform.CALENDAR, Platform.SENSOR, Platform.LIGHT",
        )
        (self.root / INTEGRATION / "light.py").write_text(
            "PARALLEL_UPDATES = 0\n\n"
            "async def async_setup_entry(hass, entry, async_add_entities):\n"
            "    pass\n",
            encoding="utf-8",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("parallel-updates:", result.stderr)
        self.assertIn("light has no verified parallel update policy", result.stderr)

    def test_canonical_pin_cannot_drift_alongside_inventory(self):
        canonical_path = self.root / OFFICIAL
        canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
        canonical["tiers"]["bronze"].remove("action-setup")
        canonical_path.write_text(json.dumps(canonical), encoding="utf-8")
        self.data["rules"].pop(0)
        self.write_inventory()
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("canonical pin", result.stderr)

    def test_new_upstream_rule_is_detected_when_a_source_snapshot_is_supplied(self):
        canonical = json.loads((self.root / OFFICIAL).read_text(encoding="utf-8"))
        lines = ["ALL_RULES = ["]
        for tier, rules in canonical["tiers"].items():
            lines.extend(f'    Rule("{rule}", ScaledQualityScaleTiers.{tier.upper()}),' for rule in rules)
        source = self.root / "quality_scale.py"
        source.write_text("\n".join([*lines, "]"]), encoding="utf-8")
        result = self.run_gate("inventory", "--upstream-source", str(source))
        self.assertEqual(result.returncode, 0, result.stderr)
        lines.append('    Rule("future-requirement", ScaledQualityScaleTiers.PLATINUM),')
        source.write_text("\n".join([*lines, "]"]), encoding="utf-8")
        result = self.run_gate("inventory", "--upstream-source", str(source))
        self.assertEqual(result.returncode, 2)
        self.assertIn("future-requirement", result.stderr)
