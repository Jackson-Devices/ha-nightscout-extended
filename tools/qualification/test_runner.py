"""Offline falsification checks for the provider-neutral runner. No downloads or services."""

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.qualification import bootstrap as runner, gate


class RunnerContract(unittest.TestCase):
    def cli(self, *args):
        with tempfile.TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()) as out:
            with patch.object(runner.shutil, "which", return_value=None), patch.object(
                runner, "_run", return_value=(1, "")
            ), patch.dict(runner.os.environ, {"QUAL_PROVISION": "0"}):
                code = runner.main(["--cache", temporary, *args])
            return code, json.loads(out.getvalue())

    def test_anonymous_and_unknown_labels_are_metadata(self):
        for args in ([], ["--provider", "unlisted-2042"]):
            code, report = self.cli(*args)
            self.assertEqual(code, 0)
            self.assertEqual(report["provider"], args[-1] if args else "unspecified")
            self.assertEqual(report["scope"], "inventory")
            self.assertEqual(report["cache"], "unused")
            self.assertIsNone(report["agreement"])

    def test_unavailable_work_never_succeeds(self):
        for args in (["--collect"], ["--representative"], ["--require", "unknown-capability"],
                     ["--require", "node24"]):
            code, report = self.cli(*args)
            self.assertNotEqual(code, 0)
            self.assertEqual(report["status"], "failed")
            self.assertIsNone(report["agreement"])

    def test_daemon_is_not_a_native_result(self):
        with patch.object(runner, "probe_docker", return_value=runner.capability("docker", True, "ready")):
            _, report = self.cli()
        self.assertEqual(report["native"]["status"], "missing")
        with patch.object(runner, "probe_docker", return_value=runner.capability("docker", True, "ready")), \
                patch.object(runner, "probe_bash", return_value=runner.capability("bash", True, "ready")):
            _, report = self.cli()
        self.assertEqual(report["native"]["status"], "unverified")

    def test_platform_venv_paths_and_private_uv_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(runner.venv_python(root, system="Windows"), root / "Scripts/python.exe")
            self.assertEqual(runner.venv_python(root, system="Linux"), root / "bin/python")
            self.assertEqual(runner.venv_python(root, system="Darwin"), root / "bin/python")
            with patch.dict(runner.os.environ, {"UV_CACHE_DIR": "shared", "UV_PYTHON_INSTALL_DIR": "shared",
                                               "UV_OFFLINE": "1"}):
                env = runner.private_uv_environment(root)
            self.assertEqual(env["UV_CACHE_DIR"], str(root / "uv-cache"))
            self.assertEqual(env["UV_PYTHON_INSTALL_DIR"], str(root / "uv-python"))
            self.assertEqual(env["UV_OFFLINE"], "1")

    def test_explicit_interpreter_is_verified_not_inferred(self):
        with tempfile.TemporaryDirectory() as temporary:
            binary = str(Path(temporary) / "python")
            with patch.dict(runner.os.environ, {"QUAL_PYTHON_313": binary}), patch.object(
                runner, "_version", return_value=(True, "3.13.12")
            ) as version:
                self.assertEqual(runner.probe_python("3.13")["status"], "present")
                self.assertEqual(version.call_args.args[0][0], binary)
                for wrong in ("3.12.10", "3.13.fake", "3.13.0rc1"):
                    version.return_value = (True, wrong)
                    self.assertEqual(runner.probe_python("3.13")["status"], "missing")
            with patch.dict(runner.os.environ, {"QUAL_PYTHON_313": "relative/python"}):
                self.assertEqual(runner.probe_python("3.13")["status"], "missing")

    def test_bash_probe_checks_execution_not_just_path(self):
        for code, output, status in ((0, "qualification-bash-ok", "present"), (0, "wrong", "missing"),
                                     (1, "qualification-bash-ok", "missing"), (127, "OSError", "missing")):
            with self.subTest(code=code, output=output), patch.object(
                runner.shutil, "which", return_value="bash"
            ), patch.object(runner, "_run", return_value=(code, output)):
                self.assertEqual(runner.probe_bash()["status"], status)
        code, report = self.cli("--require", "bash")
        self.assertNotEqual(code, 0)
        self.assertIn("bash", report["missing_required"])

    def test_node_version_requires_actual_semver(self):
        for detail, expected in (("v24.18.0", "present"), ("v22.24.0", "missing"), ("v24.fake", "missing"),
                                 ("v24.1.2-rc", "missing"), ("v24.1", "missing")):
            with patch.object(runner.shutil, "which", return_value="node"), patch.object(
                runner, "_version", return_value=(True, detail)
            ):
                self.assertEqual(runner.probe_node()["status"], expected)

    def test_cache_must_be_outside_product_checkout(self):
        with tempfile.TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()) as out:
            root = Path(temporary)
            code = runner.main(["--root", str(root), "--cache", str(root / "cache")])
            self.assertNotEqual(code, 0)
            self.assertIn("outside", json.loads(out.getvalue())["error"])
            self.assertFalse((root / "cache").exists())

    def test_fingerprint_detects_changed_workload(self):
        _, report = self.cli()
        report["groups"] = {"ha": {"packages": "one", "key": "two", "reused": False}}
        expected = runner.comparable(report)
        other = copy.deepcopy(report)
        other["provider"] = "a new runner"
        other["groups"]["ha"]["reused"] = True
        self.assertEqual(runner.comparable(other), expected)
        for field in ("packages", "key"):
            altered = copy.deepcopy(other)
            altered["groups"]["ha"][field] = "different"
            self.assertNotEqual(runner.comparable(altered), expected)
        other["test_ids"]["api"] = ["other"]
        self.assertNotEqual(runner.comparable(other), expected)

    def test_empty_and_duplicate_collections_are_rejected(self):
        for output in ("", "test_a.py::test_a\ntest_a.py::test_a"):
            with patch.object(runner, "_run", return_value=(0, output)), self.assertRaises(RuntimeError):
                runner.collect_pytest("python", [], Path.cwd())

    def test_provision_consumes_group_keys_and_checks_warm_install(self):
        calls = []

        def command(argv, **kwargs):
            calls.append((argv, kwargs))
            return 0, ""

        with tempfile.TemporaryDirectory() as temp, patch.dict(runner.os.environ, {}), \
                patch.object(runner.shutil, "which", return_value="uv"), \
                patch.object(runner, "_run", side_effect=command), \
                patch.object(runner, "_installed", return_value="measured") as measure:
            for name in ("QUAL_PYTHON_313", "QUAL_PYTHON_314"):
                runner.os.environ.pop(name, None)
            root = Path(temp)
            for group in ("api", "ha"):
                for name in runner.GROUPS[group]["requirements"]:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("pin", encoding="utf-8")

            def run():
                return runner.provision(root, root / "cache", {"3.13": "3.13.1", "3.14": "3.14.1"})

            cold, _ = run()
            self.assertEqual(len(calls), 4)
            self.assertEqual([args[3] for args, _ in calls if args[1] == "venv"], ["3.13.1", "3.14.1"])
            for _, kwargs in calls:
                self.assertEqual(kwargs["env"]["UV_CACHE_DIR"], str(root / "cache/uv-cache"))
                self.assertEqual(kwargs["env"]["UV_PYTHON_INSTALL_DIR"], str(root / "cache/uv-python"))
            self.assertEqual(run()[0], cold)
            self.assertEqual(len(calls), 4)
            (root / "tests/requirements.txt").write_text("changed", encoding="utf-8")
            changed, groups = run()
            self.assertEqual(len(calls), 6)
            self.assertNotEqual(cold["api"], changed["api"])
            self.assertEqual(cold["ha"], changed["ha"])
            self.assertTrue(groups["ha"]["reused"])
            self.assertFalse(groups["api"]["reused"])
            measure.return_value = "drift"
            with self.assertRaisesRegex(RuntimeError, "packages changed"):
                run()

    def test_interrupted_install_never_gets_reused(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(runner.shutil, "which", return_value="uv"), \
                patch.object(runner, "_run", side_effect=[(0, ""), (1, "install failed")]):
            with self.assertRaises(RuntimeError):
                runner.provision(runner.ROOT, Path(temp), {"3.13": "3.13.1", "3.14": "3.14.1"})
            self.assertEqual(list(Path(temp).rglob("ready.json")), [])

    def test_interpreter_is_measured(self):
        with self.assertRaisesRegex(RuntimeError, "wrong Python version"):
            runner._installed(Path(sys.executable), "api", "0.0.0")

    def test_empty_skipped_or_incomplete_suites_fail(self):
        self.enterContext(redirect_stderr(io.StringIO()))
        with patch.object(gate.unittest.defaultTestLoader, "discover", return_value=unittest.TestSuite()):
            self.assertEqual(gate.main(), 1)
        for attr in ("skipped", "expectedFailures", "testsRun"):
            with self.subTest(attr=attr), patch.object(gate.unittest, "TextTestRunner") as mocked:
                result = mocked.return_value.run.return_value
                result.wasSuccessful.return_value = True
                result.skipped, result.expectedFailures, result.testsRun = [], [], 1
                setattr(result, attr, [("example", "not run")] if attr != "testsRun" else 0)
                with patch.object(gate, "REQUIRED", {"RunnerContract.test_checked_in_pins"}), patch.object(
                    gate.unittest.defaultTestLoader, "discover",
                    return_value=unittest.TestSuite([RunnerContract("test_checked_in_pins")]),
                ):
                    self.assertEqual(gate.main(), 1)

    def test_checked_in_pins(self):
        stock = (runner.ROOT / "tests_parity/stock.sh").read_text(encoding="utf-8")
        for image in ("nightscout_image", "mongo_image"):
            self.assertIn("@" + runner.PINS[image], stock)
        preflight = (runner.ROOT / ".github/workflows/workflow-lint.yml").read_text(encoding="utf-8")
        self.assertIn(runner.PINS["actionlint"], preflight)
        ha = (runner.ROOT / "tests_ha/requirements.txt").read_text(encoding="utf-8")
        fixture = runner.PINS["pytest_homeassistant_custom_component"]
        self.assertIn("pytest-homeassistant-custom-component==" + fixture, ha)
