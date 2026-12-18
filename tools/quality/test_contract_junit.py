"""Negative controls for the proposed exact contract JUnit identities."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from contract_junit import PROFILES, check_current_report, inventory, verify_report


class ContractJUnitTests(unittest.TestCase):
    def test_inventory(self):
        row = {"classname": "test_native", "name": "test_value[mgdl]"}
        register = {profile: [] for profile in PROFILES}
        register["mgdl-default"] = [row]
        self.assertEqual(inventory(register)["mgdl-default"], {("test_native", "test_value[mgdl]")})
        for invalid in ({}, {**register, "mgdl-default": [row, row]},
                        {**register, "mgdl-default": [{**row, "name": ""}]},
                        {**register, "mgdl-default": []}):
            with self.assertRaises(ValueError):
                inventory(invalid)

    def test_report_controls(self):
        required = frozenset({("test_native", "test_value[mgdl]")})
        case = '<testcase classname="test_native" name="test_value[mgdl]"></testcase>'
        def report(cases):
            return f"<testsuites><testsuite>{cases}</testsuite></testsuites>".encode()
        verify_report(report(case), required)
        for bad in ("", case * 2, case.replace("test_native", "fake.test_native"),
                    case.replace("[mgdl]", "[mmol]"),
                    *(case.replace("</testcase>", f"<{tag}/></testcase>") for tag in ("failure", "error", "skipped"))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify_report(report(bad), required)
        with self.assertRaises(ValueError):
            verify_report(b'<!DOCTYPE testsuite><testsuite/>', required)

    def test_current_report_contract_binding(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            event = root / "event.json"
            event.write_text(json.dumps({"pull_request": {"number": 42, "base": {"sha": "a" * 40}}}))
            contract = root / "acceptance/pr-42/contract.json"
            contract.parent.mkdir(parents=True)
            register = {profile: [] for profile in PROFILES}
            register["api"] = [{"classname": "test_native", "name": "test_value"}]
            doc = {"pr": 42, "base": "a" * 40, "required_junit": register}
            contract.write_text(json.dumps(doc))
            report = root / "current.xml"
            report.write_text('<testsuite><testcase classname="test_native" name="test_value"/></testsuite>')
            with patch.dict("os.environ", {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)}):
                check_current_report("api", report, root)
                with self.assertRaisesRegex(ValueError, "Missing fresh"):
                    check_current_report("api", root / "absent.xml", root)
                for bad in ({**doc, "base": "b" * 40}, {**doc, "pr": 41}):
                    contract.write_text(json.dumps(bad))
                    with self.assertRaisesRegex(ValueError, "Stale or foreign"):
                        check_current_report("api", report, root)
