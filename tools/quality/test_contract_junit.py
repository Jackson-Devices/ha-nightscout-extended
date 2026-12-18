"""Negative controls for the proposed exact contract JUnit identities."""
import unittest

from contract_junit import PROFILES, inventory, verify_report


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
