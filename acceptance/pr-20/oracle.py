"""Run named controls and compute independent observations for the frozen rows on #20."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest

root = Path.cwd()
sys.path[:0] = [str(root), str(root / ".github/scripts")]
from tools.qualification.eligibility import decision, verdict  # noqa: E402


def observe(item):
    data = item["inputs"]
    if "node" in data:
        suite = unittest.defaultTestLoader.loadTestsFromName(data["node"])
        cases = list(suite)
        if len(cases) != 1 or cases[0].id() != data["node"]:
            raise RuntimeError("missing test node")
        with redirect_stdout(StringIO()):
            result = unittest.TextTestRunner(stream=StringIO()).run(suite)
        if result.testsRun != 1 or result.skipped or result.expectedFailures or result.errors:
            raise RuntimeError("missing, skipped or broken test")
        return result.wasSuccessful()
    if "x" in data:
        record = {"test": item["test"], "inputs": data, "expected": data["x"] > 10 if data["available"] else None}
        actual = None if not data["available"] else data["x"] == 11
        return verdict({item["test"]: record}, [
            {"test": item["test"], "inputs": data, "status": "executed", "actual": actual}
        ])[0]
    return decision({k.upper(): v for k, v in data.items()})[0]


rows = json.load(sys.stdin)
print(json.dumps([{**item, "status": "executed", "actual": observe(item)} for item in rows]))
