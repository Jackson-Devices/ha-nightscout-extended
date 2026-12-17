"""Offline controls for packet drift and independent verification of a handback."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.qualification import evidence, queue

PLAN = queue.load_json(evidence.PACKET / "plan.json")
PACKET = "b" * 40
TREE = "c" * 40
DATA = b"synthetic receipt evidence"
PROOF = "sha256:" + hashlib.sha256(DATA).hexdigest()


def receipt(task, *dependencies):
    row = next(item for item in PLAN["jobs"] if item["id"] == task)
    obj = queue.load_json(evidence.PACKET / "receipt.json")
    obj.update(
        task=task, packet_commit=PACKET, product_tree=TREE, worker="synthetic-author",
        dependencies=list(dependencies), unexecuted=[],
        environment={"versions": ["fixture 1"], "profile": "offline", "clock": "UTC", "seed": "one"},
        control={"status": "PASS", "change": "operator", "baseline": "green", "failure": "red",
                 "restored": "green", "gap": ""},
    )
    item = obj["results"][0]
    obj["results"] = [
        dict(item, case=case, expected="synthetic", authority="fixture", command="example",
             evidence=PROOF, observed="synthetic", status="PASS")
        for case in row["cases"]
    ]
    return obj


class EvidenceContract(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.reviews = {}
        self.blob = self.folder / "evidence" / PROOF[7:]
        self.blob.parent.mkdir()
        self.blob.write_bytes(DATA)

    def save(self, item):
        key = item["task"]
        data = json.dumps(item).encode()
        (self.folder / f"{key}.json").write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        self.reviews[key] = {"reviewer": "independent", "usable": True, "sha256": digest}
        return digest

    def verify(self, task):
        return evidence.verify_chain(PLAN, task, self.folder, self.reviews, PACKET, TREE)

    def test_real_plan_and_briefs(self):
        jobs = evidence.check_plan(PLAN)
        self.assertEqual(len(jobs), 15)
        self.assertEqual(sum(len(row["cases"]) for row in jobs.values()), 49)

    def test_packet_drift_rejected(self):
        for key, index, value in [
            ("candidate", None, "e" * 40), ("write_scope", None, ["*"]), ("initial_ready", None, []),
            ("id", 1, "Q01"), ("cases", 1, ["Q02-1"]), ("after", 4, ["Q05"]), ("after", 5, ["Q03"]),
            ("brief", 2, "Q14.md"), ("deliver", 0, "invented"),
        ]:
            plan = copy.deepcopy(PLAN)
            target = plan if index is None else plan["jobs"][index]
            target[key] = value
            with self.subTest(key=key, index=index), self.assertRaises(ValueError):
                evidence.check_plan(plan)

    def test_rejects_placeholder_evidence_and_moving_links(self):
        for key, value in [
            ("command", None), ("observed", None), ("observed", []), ("authority", " "),
            ("expected", False), ("gap", None), ("status", []), ("evidence", 1),
            ("evidence", "https://github.com/Jackson-Devices/ha-nightscout-extended/tree/main"),
            ("evidence", "https://github.com/Jackson-Devices/ha-nightscout-extended/commit/" + TREE + "?x=1"),
        ]:
            item = receipt("Q01")
            item["results"][0][key] = value
            self.save(item)
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.verify("Q01")

    def test_digest_must_match_actual_bytes(self):
        self.save(receipt("Q01"))
        self.verify("Q01")
        self.blob.write_bytes(b"incorrect")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.verify("Q01")
        self.blob.unlink()
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            self.verify("Q01")

    def test_no_unbound_or_self_approved_receipt(self):
        for key, value in [
            ("worker", ""), ("packet_commit", "a" * 40), ("candidate", "d" * 40), ("product_tree", PACKET),
            ("environment", {}), ("dependencies", ["e" * 64]), ("independent_review", "approved"),
            ("unexecuted", ["Q01-1"]), ("results", [None]), ("control", {"status": "BLOCKED"}),
        ]:
            item = receipt("Q01")
            item[key] = value
            self.save(item)
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.verify("Q01")

    def test_transitive_receipts_and_review_binding(self):
        one = self.save(receipt("Q01"))
        five = self.save(receipt("Q05", one))
        self.save(receipt("Q10", one, five))
        self.assertEqual(self.verify("Q10")["prerequisites"], ["Q01", "Q05"])
        for field, value in (("reviewer", "SYNTHETIC-AUTHOR"), ("usable", False), ("sha256", "a" * 64)):
            with patch.dict(self.reviews["Q05"], {field: value}), self.assertRaises(ValueError):
                self.verify("Q10")
        # Even re-reviewing a changed ancestor cannot silently credit an old handback.
        ancestor = receipt("Q01")
        ancestor["results"][0]["observed"] = "new observation"
        self.save(ancestor)
        with self.assertRaisesRegex(ValueError, "stale dependency"):
            self.verify("Q10")

    def test_reportable_failure_and_blocker_never_grant_review(self):
        item = receipt("Q01")
        item["results"][0]["status"] = "FAIL"
        item["results"][1].update(status="BLOCKED", gap="missing host", command="", observed="", evidence="")
        item["unexecuted"] = ["Q01-2"]
        item["control"].update(status="BLOCKED", gap="baseline failed")
        digest = self.save(item)
        self.reviews.clear()
        summary = self.verify("Q01")
        self.assertEqual(summary["results"], ["FAIL", "BLOCKED", "PASS"])
        self.assertEqual(summary["review"], "pending")
        self.save(receipt("Q05", digest))
        with self.assertRaisesRegex(ValueError, "missing or stale"):
            self.verify("Q05")

    def test_invalid_json_and_interrupted_ledger(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":{"b":0,"b":1}}'):
            with self.assertRaises(ValueError):
                queue.strict_json(raw)
        path = self.folder / "ledger.json"
        ledger = queue.load_ledger(path)
        queue.dispatch(ledger, "Q01")
        queue.save_ledger(path, ledger)
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            queue.save_ledger(path, {"attempts": []})
        self.assertEqual(queue.load_ledger(path), ledger)
        self.assertEqual(queue.dispatch(queue.load_ledger(path), "Q01")["action"], "resume")
