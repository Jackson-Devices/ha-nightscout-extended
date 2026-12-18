"""A decision is reproducible. No worker-supplied 'done' or 'landed' flags."""

import copy
from itertools import product
import unittest

from tools.qualification.eligibility import decision, expand, landed, parse, verdict


def threshold_cases():
    cases = []
    for i, (mode, available, x) in enumerate(product(("legacy", "v3"), (True, False), (9, 10, 11))):
        cases.append({"test": f"test_age_{i}", "inputs": {"available": available, "mode": mode, "x": x},
                      "expected": {9: False, 10: False, 11: True}[x] if available else None})
    return [{"id": "AC-1", "claim": "Exercise both modes and equality", "oracle": "Strict synthetic fixture threshold",
             "axes": {"available": [True, False], "mode": ["legacy", "v3"], "x": [9, 10, 11]}, "cases": cases}]


class EligibilityTests(unittest.TestCase):
    def test_decision_table(self):
        count = 0
        for values in product((False, True), repeat=6):
            flags = dict(zip("RSCVIU", values))
            status, missing = decision(flags)
            self.assertEqual(missing, sorted(k for k in flags if not flags[k]))
            self.assertEqual(status, "ELIGIBLE" if all(values) else "HOLD")
            count += status == "ELIGIBLE"
        self.assertEqual(count, 1)
        for value in (None, "true", 0, 1, [], 1.0):
            with self.assertRaises(ValueError):
                decision({**flags, "C": value})
        for bad in ({}, {**flags, "other": True}, {"done": True}):
            with self.assertRaises(ValueError):
                decision(bad)

    def test_required_cases(self):
        specs = threshold_cases()
        expected = expand(specs)
        rows = [{"test": t, "inputs": c["inputs"], "actual": c["expected"], "status": "executed"}
                for t, c in expected.items()]
        for i in range(len(rows)):
            self.assertEqual(verdict(expected, rows[:i] + rows[i + 1:]), ("INCOMPLETE", [rows[i]["test"]]))
            bad = copy.deepcopy(specs)
            del bad[0]["cases"][i]
            with self.assertRaises(ValueError):
                expand(bad)
        for state in ("skipped", "cancelled", "failure", "PASS", "neutral", None):
            self.assertEqual(verdict(expected, [{**rows[0], "status": state}, *rows[1:]])[0], "INCOMPLETE")
        for extra in (rows[0], {**rows[0], "test": "test_unknown"}):
            with self.assertRaises(ValueError):
                verdict(expected, rows + [extra])
        for bad in ([], [specs[0], specs[0]]):
            with self.assertRaises(ValueError):
                expand(bad)
        with self.assertRaises(ValueError):
            parse('{"R":false,"R":true}')
        with self.assertRaises(ValueError):
            expand([{**specs[0], "cases": [specs[0]["cases"][0]] * 12}])
        self.assertEqual(verdict(expected, [dict(rows[0], actual=0), *rows[1:]])[0], "FAIL")

    def test_boundaries(self):
        expected = expand(threshold_cases())
        self.assertEqual(len(expected), 12)

        def exercise(compare):
            return verdict(expected, [
                {"test": test, "inputs": case["inputs"], "status": "executed",
                 "actual": compare(case["inputs"]["x"]) if case["inputs"]["available"] else None}
                for test, case in expected.items()
            ])

        self.assertEqual(exercise(lambda x: x > 10), ("PASS", []))
        self.assertEqual(exercise(lambda x: x >= 10), ("FAIL", ["test_age_1", "test_age_7"]))
        self.assertEqual(exercise(lambda x: x > 10), ("PASS", []))

    def test_verdicts(self):
        self.assertEqual(verdict(expand(threshold_cases()), [])[0], "INCOMPLETE")
        pr = {"merged": True, "merged_at": "2026-12-17", "base": {"ref": "stage"}, "merge_commit_sha": "new"}
        self.assertFalse(landed(pr, "main", {"new"}, True))
        self.assertFalse(landed(pr, "stage", {"old"}, True))
        self.assertFalse(landed(pr, "stage", {"new"}, False))
        self.assertFalse(landed({**pr, "merged": False}, "stage", {"new"}, True))
        self.assertTrue(landed(pr, "stage", {"new"}, True))


if __name__ == "__main__":
    unittest.main()
