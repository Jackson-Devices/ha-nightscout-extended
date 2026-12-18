"""Acceptance tests for the qualification tooling. These tests do not release anything."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tests_parity.runtime import allocate, port_for
from tools.qualification.bootstrap import (
    check_fixture, comparable, private_uv_environment, probe_bash, probe_node, representative_status, venv_python,
)
from tools.qualification.cache import cache_is_clean, fixture_digest, keys_for, rebuilds
from tools.qualification.queue import dispatch, load_ledger, save_ledger, validate_receipt

ROOT = Path(__file__).resolve().parents[2]
PLAN = {
    "candidate": "27e251a1761b8e919d0adababf63ab2307ef21c7",
    "jobs": [
        {"id": "Q01", "cases": ["Q01-1", "Q01-2"], "after": []},
        {"id": "Q05", "cases": ["Q05-1"], "after": ["Q01"]},
    ],
}
PACKET = "b" * 40
TREE = "75502d395573d3a271b0d7577b6db3a2e3ad4405"


def _result(case: str, status: str = "PASS") -> dict:
    return {
        "case": case,
        "status": status,
        "expected": "expected",
        "authority": "authority",
        "observed": "observed",
        "command": "python -m pytest example -q",
        "evidence": "https://github.com/Jackson-Devices/ha-nightscout-extended/commit/27e251a1761b8e919d0adababf63ab2307ef21c7",
        "gap": "",
    }


def _receipt(task: str, cases: list[str], *, dependencies: list[str] | None = None, tree: str = TREE) -> dict:
    return {
        "task": task,
        "candidate": PLAN["candidate"],
        "product_tree": tree,
        "packet_commit": PACKET,
        "worker": "worker-1",
        "environment": {"versions": ["fixture-1"], "profile": "offline", "clock": "UTC", "seed": "one"},
        "independent_review": "pending",
        "unexecuted": [],
        "dependencies": dependencies or [],
        "results": [_result(case) for case in cases],
        "control": {
            "change": "flip one comparison",
            "baseline": "passed",
            "failure": "assertion failed",
            "restored": "passed",
            "status": "PASS",
        },
    }


class QueueAcceptanceTest(unittest.TestCase):
    def test_rejects_duplicate_missing_tree_pass_and_control(self) -> None:
        receipt = _receipt("Q01", ["Q01-1", "Q01-1"])
        errors = validate_receipt(PLAN, receipt, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("duplicate" in item for item in errors))
        self.assertTrue(any("missing" in item for item in errors))

        unproven = _receipt("Q01", ["Q01-1", "Q01-2"])
        unproven["results"][0]["command"] = " "
        unproven["results"][0]["evidence"] = ""
        errors = validate_receipt(PLAN, unproven, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("without command, evidence, and observation" in item for item in errors))

        wrong_tree = _receipt("Q01", ["Q01-1", "Q01-2"], tree="0" * 40)
        errors = validate_receipt(PLAN, wrong_tree, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("product tree" in item for item in errors))

        broken = _receipt("Q01", ["Q01-1", "Q01-2"])
        broken["control"] = {"status": "PASS", "change": "", "baseline": "", "failure": "", "restored": ""}
        errors = validate_receipt(PLAN, broken, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("control is missing" in item for item in errors))

        invalid = _receipt("Q01", ["Q01-1", "Q01-2"])
        invalid["control"]["status"] = "SKIPPED"
        errors = validate_receipt(PLAN, invalid, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("invalid control" in item for item in errors))

    def test_rejects_stale_dependency_digest(self) -> None:
        current = hashlib.sha256(b"current-q01").hexdigest()
        stale = hashlib.sha256(b"old-q01").hexdigest()
        receipt = _receipt("Q05", ["Q05-1"], dependencies=[stale])
        inputs = dict(expected_packet=PACKET, expected_tree=TREE, dependency_digests={"Q01": current})
        errors = validate_receipt(PLAN, receipt, **inputs)
        self.assertTrue(any("stale dependency" in item for item in errors))
        fresh = _receipt("Q05", ["Q05-1"], dependencies=[current])
        self.assertEqual(validate_receipt(PLAN, fresh, **inputs), [])

    def test_rejects_unobserved_gap_local_path_and_secret(self) -> None:
        unobserved = _receipt("Q01", ["Q01-1", "Q01-2"])
        unobserved["results"][0]["status"] = "FAIL"
        unobserved["results"][0]["observed"] = " "
        errors = validate_receipt(PLAN, unobserved, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("without command, evidence, and observation" in item for item in errors))

        gapped = _receipt("Q01", ["Q01-1", "Q01-2"])
        gapped["results"][0]["gap"] = "one combination was not run"
        errors = validate_receipt(PLAN, gapped, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("recording a gap" in item for item in errors))

        local = _receipt("Q01", ["Q01-1", "Q01-2"])
        local["results"][0]["evidence"] = "/tmp/trace.json"
        errors = validate_receipt(PLAN, local, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("local path or secret" in item for item in errors))

        secret = _receipt("Q01", ["Q01-1", "Q01-2"])
        secret["results"][0]["evidence"] = (
            "https://github.com/Jackson-Devices/ha-nightscout-extended/commit/27e251a?api-secret=abc"
        )
        errors = validate_receipt(PLAN, secret, expected_packet=PACKET, expected_tree=TREE, dependency_digests={})
        self.assertTrue(any("local path or secret" in item for item in errors))

    def test_interrupt_and_resume_does_not_dispatch_twice(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ledger.json"
            ledger = load_ledger(path)
            first = dispatch(ledger, "Q01")
            save_ledger(path, ledger)
            interrupted = load_ledger(path)
            second = dispatch(interrupted, "Q01")
            self.assertEqual(first, {"action": "assign", "task": "Q01", "attempt": 1})
            self.assertEqual(second, {"action": "resume", "task": "Q01", "attempt": 1})
            self.assertEqual(len(interrupted["attempts"]), 1)


class CacheAcceptanceTest(unittest.TestCase):
    def test_one_changed_input_rebuilds_only_that_group(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, spec in {
                "tests/requirements.txt": b"pytest==9.2.0\n",
                "tests_ha/requirements.txt": b"pytest-homeassistant-custom-component==0.13.375\n",
                "tests_parity/requirements.txt": b"pytest==9.0.3\n",
                "tools/quality/requirements-ha-toolchain.txt": b"coverage==7.16.2\n",
                ".github/scripts/requirements-preflight.txt": b"PyYAML==6.0.3\n",
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(spec)
            (root / "tests/fixtures").mkdir(parents=True)
            (root / "tests/fixtures/sample.json").write_text('{"kind":"sample"}\n')
            (root / "tests_parity/fixtures").mkdir(parents=True)
            (root / "tests_parity/fixtures/sample.json").write_text('{"kind":"parity","API_SECRET=": "not-stored"}\n')
            versions = {"3.13": "3.13.18", "3.14": "3.14.11"}
            before = keys_for(root, versions=versions, system="Linux", machine="x86_64")
            (root / "tests/requirements.txt").write_bytes(b"pytest==9.2.1\n")
            after_api = keys_for(root, versions=versions, system="Linux", machine="x86_64")
            self.assertEqual(rebuilds(before, after_api), ["api"])
            (root / "tests_parity/fixtures/sample.json").write_text('{"kind":"parity","changed":true}\n')
            after_fixture = keys_for(root, versions=versions, system="Linux", machine="x86_64")
            self.assertEqual(rebuilds(after_api, after_fixture), ["parity"])
            api_fixtures = fixture_digest(root, ("tests/fixtures",))
            parity_fixtures = fixture_digest(root, ("tests_parity/fixtures",))
            self.assertNotEqual(api_fixtures, parity_fixtures)
            cache = root / "cache"
            cache.mkdir()
            (cache / "keys.json").write_text(json.dumps(after_fixture))
            self.assertEqual(cache_is_clean(cache), [])

    def test_offline_install_uses_the_provisioned_cache(self) -> None:
        uv = shutil.which("uv")
        if uv is None:
            self.fail("uv is required to prove offline installation")
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            env = private_uv_environment(cache)
            # Use a new environment. Reinstalling an already satisfied package proves nothing.
            for mode in ("online", "offline"):
                path = cache / mode
                if mode == "offline":
                    env["UV_OFFLINE"] = "1"
                for args in (
                    ["venv", "--python", "python3.13", str(path)],
                    ["pip", "install", "--python", str(venv_python(path)), "-r", "tests/requirements.txt"],
                    ["pip", "check", "--python", str(venv_python(path))],
                ):
                    done = subprocess.run([uv, *args], cwd=ROOT, check=False, text=True, capture_output=True, env=env)
                    self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(cache_is_clean(cache), [])


class HarnessAcceptanceTest(unittest.TestCase):
    def setUp(self) -> None:
        capability = probe_bash()
        self.assertEqual(capability["status"], "present", capability["detail"])

    def test_python_and_shell_ports_match_and_runs_stay_isolated(self) -> None:
        ids = ["0000000a", "0000000b", "abcdef10"]
        for run_id in ids:
            python_port = subprocess.check_output(
                [sys.executable, str(ROOT / "tests_parity/runtime.py"), "port", "--run-id", run_id],
                text=True,
            ).strip()
            shell_port = subprocess.check_output(
                ["bash", "-c", f'echo $((20000 + 16#{run_id} % 20000))'],
                text=True,
            ).strip()
            self.assertEqual(python_port, shell_port)
        first = subprocess.check_output(
            [sys.executable, str(ROOT / "tests_parity/runtime.py"), "port", "--run-id", ids[0]], text=True,
        )
        second = subprocess.check_output(
            [sys.executable, str(ROOT / "tests_parity/runtime.py"), "port", "--run-id", ids[1]], text=True,
        )
        self.assertNotEqual(first, second)
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            wrapper = base / "bin"
            wrapper.mkdir()
            docker = wrapper / "docker"
            docker.write_text(
                "#!/bin/sh\nexec python3 " + sh_quote(str(ROOT / "tools/qualification/fake_docker.py")) + ' "$@"\n'
            )
            docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
            state = base / "docker.json"
            env = os.environ.copy()
            env["PATH"] = str(wrapper) + os.pathsep + env.get("PATH", "")
            env["PARITY_FAKE_DOCKER"] = str(state)
            env["PARITY_SYNTHETIC"] = "1"
            runs = {}
            for run_id, profile in (("0000000a", "mgdl-default"), ("0000000b", "mmol-custom")):
                state_dir = base / run_id
                env["PARITY_STATE_DIR"] = str(state_dir)
                env["PARITY_RUN_ID"] = run_id
                done = subprocess.run(
                    ["bash", str(ROOT / "tests_parity/stock.sh"), "start", profile],
                    check=False, text=True, capture_output=True, env=env,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                secret = (state_dir / "secret").read_text()
                self.assertTrue(secret)
                self.assertNotIn(secret, done.stdout)
                self.assertNotIn(secret, done.stderr)
                self.assertEqual((state_dir / "profile").read_text(), profile)
                runs[run_id] = json.loads((state_dir / "identity.json").read_text())
            self.assertNotEqual(runs["0000000a"]["port"], runs["0000000b"]["port"])
            stored = json.loads(state.read_text())
            self.assertIn("parity-ns-0000000a", stored["containers"])
            self.assertIn("parity-ns-0000000b", stored["containers"])
            env["PARITY_STATE_DIR"] = str(base / "0000000a")
            env["PARITY_RUN_ID"] = "0000000a"
            stored["containers"]["parity-ns-0000000a"]["labels"]["org.nightscout.parity.run"] = "other"
            state.write_text(json.dumps(stored))
            refused = subprocess.run(
                ["bash", str(ROOT / "tests_parity/stock.sh"), "stop"],
                check=False, text=True, capture_output=True, env=env,
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("parity-ns-0000000b", json.loads(state.read_text())["containers"])
            stored = json.loads(state.read_text())
            stored["containers"]["parity-ns-0000000a"]["labels"]["org.nightscout.parity.run"] = "0000000a"
            state.write_text(json.dumps(stored))
            stopped = subprocess.run(
                ["bash", str(ROOT / "tests_parity/stock.sh"), "stop"],
                check=False, text=True, capture_output=True, env=env,
            )
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            remaining = json.loads(state.read_text())
            self.assertNotIn("parity-ns-0000000a", remaining["containers"])
            self.assertIn("parity-ns-0000000b", remaining["containers"])
            self.assertIn("parity-net-0000000b", remaining["networks"])
            recovered = subprocess.run(
                ["bash", str(ROOT / "tests_parity/stock.sh"), "start", "mgdl-default"],
                check=False, text=True, capture_output=True, env=env,
            )
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertIn("parity-ns-0000000a", json.loads(state.read_text())["containers"])
            env["PARITY_STATE_DIR"] = str(base / "0000000b")
            env["PARITY_RUN_ID"] = "0000000b"
            other = subprocess.run(
                ["bash", str(ROOT / "tests_parity/stock.sh"), "stop"],
                check=False, text=True, capture_output=True, env=env,
            )
            self.assertEqual(other.returncode, 0, other.stderr)
            self.assertNotIn("parity-ns-0000000b", json.loads(state.read_text())["containers"])
            self.assertIn("parity-ns-0000000a", json.loads(state.read_text())["containers"])
            env["PARITY_STATE_DIR"] = str(base / "0000000a")
            env["PARITY_RUN_ID"] = "0000000a"
            finished = subprocess.run(
                ["bash", str(ROOT / "tests_parity/stock.sh"), "stop"],
                check=False, text=True, capture_output=True, env=env,
            )
            self.assertEqual(finished.returncode, 0, finished.stderr)
            final = json.loads(state.read_text())
            self.assertEqual(final["containers"], {})
            self.assertEqual(final["networks"], {})

    def test_shared_port_and_retarget_fail_closed(self) -> None:
        first = second = None
        seen: dict[int, str] = {}
        for number in range(100000):
            run_id = f"{number:08x}"
            port = port_for(run_id)
            if port in seen:
                first, second = seen[port], run_id
                break
            seen[port] = run_id
        self.assertIsNotNone(first)
        assert first and second
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            occupied = base / "occupied"
            allocate(occupied, first)
            with self.assertRaises(ValueError):
                allocate(occupied, second)
            wrapper = base / "bin"
            wrapper.mkdir()
            docker = wrapper / "docker"
            docker.write_text(
                "#!/bin/sh\nexec python3 " + sh_quote(str(ROOT / "tools/qualification/fake_docker.py")) + ' "$@"\n'
            )
            docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
            state = base / "docker.json"
            env = os.environ.copy()
            env["PATH"] = str(wrapper) + os.pathsep + env.get("PATH", "")
            env["PARITY_FAKE_DOCKER"] = str(state)
            env["PARITY_SYNTHETIC"] = "1"

            def start(run_id: str) -> subprocess.CompletedProcess[str]:
                run_env = dict(env)
                run_env["PARITY_STATE_DIR"] = str(base / run_id)
                run_env["PARITY_RUN_ID"] = run_id
                return subprocess.run(
                    ["bash", str(ROOT / "tests_parity/stock.sh"), "start", "mgdl-default"],
                    check=False, text=True, capture_output=True, env=run_env,
                )

            opened = start(first)
            self.assertEqual(opened.returncode, 0, opened.stderr)
            collided = start(second)
            self.assertNotEqual(collided.returncode, 0, collided.stdout)
            self.assertIn(f"parity-ns-{first}", json.loads(state.read_text())["containers"])
            self.assertNotIn(f"parity-ns-{second}", json.loads(state.read_text())["containers"])


class BootstrapAcceptanceTest(unittest.TestCase):
    def test_node_22_is_not_accepted_as_node_24(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            if os.name == "nt":
                binary = Path(temporary) / "node.cmd"
                binary.write_text("@echo off\necho v22.24.0\n")
            else:
                binary = Path(temporary) / "node"
                binary.write_text("#!/bin/sh\necho v22.24.0\n")
                binary.chmod(0o755)
            previous = os.environ.get("PATH")
            os.environ["PATH"] = temporary + os.pathsep + (previous or "")
            try:
                result = probe_node()
            finally:
                if previous is None:
                    os.environ.pop("PATH")
                else:
                    os.environ["PATH"] = previous
            self.assertEqual(result["status"], "missing")
            self.assertIn("v22.24.0", result["detail"])

    def test_representative_failure_is_not_exit_zero(self) -> None:
        self.assertEqual(representative_status({"representative": {"status": "missing"}}), 1)
        failed = {"representative": {"api": {"exit": 1}, "card": {"exit": 0}, "ha": {"exit": 0}}}
        self.assertEqual(representative_status(failed), 1)
        passed = {"representative": {"api": {"exit": 0}, "card": {"exit": 0}, "ha": {"exit": 0}}}
        self.assertEqual(representative_status(passed), 1)  # No collection or pass counts.
        passed["test_ids"] = {name: [name] for name in passed["representative"]}
        for result in passed["representative"].values():
            result["passed"] = 1
        self.assertEqual(representative_status(passed), 0)
        passed["representative"]["ha"]["passed"] = 0
        self.assertEqual(representative_status(passed), 1)

    def test_broken_fixture_fails_until_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "fixture.json"
            path.write_text(json.dumps({"kind": "qualification-fixture", "value": "synthetic"}) + "\n")
            self.assertEqual(check_fixture(path), 0)
            path.write_text(json.dumps({"kind": "qualification-fixture", "value": ""}) + "\n")
            self.assertEqual(check_fixture(path), 1)
            path.write_text("{")
            self.assertEqual(check_fixture(path), 1)
            path.write_text(json.dumps({"kind": "qualification-fixture", "value": "synthetic"}) + "\n")
            self.assertEqual(check_fixture(path), 0)

    def test_providers_agree_on_cold_and_cached_runs(self) -> None:
        # All invocations here share one host. Labels cannot attest to different providers.
        capability = probe_bash()
        self.assertEqual(capability["status"], "present", capability["detail"])
        with tempfile.TemporaryDirectory() as temporary:
            reports = []
            bootstrap = ROOT / "tools/qualification/bootstrap.py"
            for index, label in enumerate(("cursor", "codex", None, "future-runner.42")):
                if index < 2:
                    command = ["bash", str(bootstrap.with_name(f"{label}.sh"))]
                else:
                    command = [sys.executable, str(bootstrap)]
                    if label:
                        command.extend(["--provider", label])
                for expected in ("cold", "cached"):
                    if index >= 2 and expected == "cold":
                        continue  # The next two calls reuse the second cache with different metadata.
                    cache = Path(temporary) / str(min(index, 1))
                    done = subprocess.run(
                        [*command, "--cache", str(cache), "--representative"],
                        check=False, text=True, capture_output=True, cwd=ROOT,
                        env=dict(os.environ, UV_OFFLINE="1") if expected == "cached" else os.environ.copy(),
                    )
                    self.assertEqual(done.returncode, 0, (done.stderr[-800:], done.stdout[-800:]))
                    report = json.loads(done.stdout)
                    self.assertEqual(report["cache"], expected)
                    self.assertEqual(report["provider"], label or "unspecified")
                    self.assertEqual(report["status"], "ok")
                    self.assertIn(report["native"]["status"], {"unverified", "missing"})
                    self.assertTrue(report["agreement"])
                    if reports:
                        self.assertEqual(comparable(report), comparable(reports[0]))
                        self.assertEqual(report["agreement"], reports[0]["agreement"])
                    reports.append(report)
            for report in reports:
                self.assertIn("269 passed", report["representative"]["api"]["tail"])
                self.assertIn("passed", report["representative"]["ha"]["tail"])
                self.assertEqual(report["representative"]["card"]["passed"], 37)
                for suite in ("api", "card", "ha"):
                    checks = report["representative"][suite]
                    self.assertEqual(checks["exit"], 0)
                    self.assertGreater(checks["passed"], 0)
                    self.assertEqual(checks["passed"], len(report["test_ids"][suite]))


def sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


if __name__ == "__main__":
    unittest.main()
