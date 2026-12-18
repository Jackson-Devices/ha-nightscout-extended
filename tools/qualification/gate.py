"""Execute qualification tests. Empty, skipped or incomplete runs are failures."""

from pathlib import Path
import sys
import unittest


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


REQUIRED = {
    "BootstrapAcceptanceTest.test_providers_agree_on_cold_and_cached_runs",
    "CacheAcceptanceTest.test_offline_install_uses_the_provisioned_cache",
    "HarnessAcceptanceTest.test_python_and_shell_ports_match_and_runs_stay_isolated",
    "HarnessAcceptanceTest.test_shared_port_and_retarget_fail_closed",
    "QueueAcceptanceTest.test_interrupt_and_resume_does_not_dispatch_twice",
    "RunnerContract.test_provision_consumes_group_keys_and_checks_warm_install",
    "EvidenceContract.test_real_plan_and_briefs",
    "EvidenceContract.test_transitive_receipts_and_review_binding",
    "RunnerContract.test_platform_venv_paths_and_private_uv_directories",
    "RunnerContract.test_explicit_interpreter_is_verified_not_inferred",
    "RunnerContract.test_bash_probe_checks_execution_not_just_path",
    "RunnerContract.test_cache_must_be_outside_product_checkout",
    "RunnerContract.test_node_version_requires_actual_semver",
    "BootstrapAcceptanceTest.test_node_22_is_not_accepted_as_node_24",
    "RunnerContract.test_daemon_is_not_a_native_result",
}


def main():
    folder = Path(__file__).resolve().parent
    suite = unittest.defaultTestLoader.discover(str(folder), pattern="test_*.py")
    ids = list(test_ids(suite))
    names = [".".join(item.split(".")[-2:]) for item in ids]
    if len(ids) != len(set(ids)) or any(names.count(name) != 1 for name in REQUIRED):
        print("Missing or duplicated qualification controls", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures
            or result.testsRun != len(ids)):
        print("Qualification requires complete execution with no skips or expected failures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
