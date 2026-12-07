"""Check the repository's Actions entry points and mandatory preflight edges."""

import importlib.util
import re
import sys
from pathlib import Path

import yaml


BOOL_TAG = "tag:yaml.org,2002:bool"
PIN = re.compile(r"[^@]+@[0-9a-f]{40}")
LINT = "./.github/workflows/workflow-lint.yml"
SCAN = "./.github/workflows/codeql-scan.yml"
PARITY = "./.github/workflows/parity.yml"
SUCCESS = "needs.preflight.result == 'success'"
POLICY_READ = {"contents": "read", "issues": "read", "pull-requests": "read"}
OPT_IN = "vars.CODEQL_ADVANCED_ENABLED == 'true'"
READ = {"contents": "read"}
SECURITY_WRITE = {**READ, "security-events": "write"}
KNOWN_VALIDATE_JOBS = {
    "preflight", "hassfest", "hacs", "tests", "tests-card", "tests-ha",
    "lint", "dependency-review", "codeql-enabled", "codeql",
}


class WorkflowLoader(yaml.SafeLoader):
    # Actions treats "on" as a key, not as a YAML 1.1 boolean.
    yaml_implicit_resolvers = {
        first: [rule for rule in rules if rule[0] != BOOL_TAG]
        for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        result = {}
        for key, value in self.construct_pairs(node, deep=deep):
            if key in result:
                raise yaml.MarkedYAMLError(problem="duplicate key", problem_mark=node.start_mark)
            result[key] = value
        return result


WorkflowLoader.add_implicit_resolver(BOOL_TAG, re.compile(r"^(?:true|false)$", re.I), list("tTfF"))


def expression(text):
    return "$" + "{{ " + text + " }}"


def checked_condition(actual, expected):
    return isinstance(actual, str) and actual.split() == expression(expected).split()


def caller(filename):
    return f"startsWith(github.workflow_ref, format('{{0}}/.github/workflows/{filename}@', github.repository))"


def check_lint_job(job, error, has_parity):
    if set(job) != {"runs-on", "timeout-minutes", "steps"} or job.get("runs-on") != "ubuntu-24.04":
        error("preflight runner must be the unconditional hosted Ubuntu lint job")
    timeout = job.get("timeout-minutes")
    if type(timeout) is not int or not 1 <= timeout <= 5:
        error("preflight timeout must be 1–5 minutes")
    steps = job.get("steps")
    step_keys = [
        "actions/checkout", "actions/setup-python", "Check workflow gates",
        "actions/setup-node", "Check Python and card syntax", "Lint workflows and changelog script",
    ]
    if not isinstance(steps, list) or len(steps) != len(step_keys):
        error("preflight must contain only its checkout, setup and lint steps")
        return
    for step, key in zip(steps, step_keys):
        if not isinstance(step, dict):
            error("malformed preflight step")
            continue
        if "if" in step or "working-directory" in step or "env" in step:
            error("preflight steps must run unconditionally in the checked-out tree")
        if key.startswith("actions/"):
            reference = step.get("uses", "")
            if not isinstance(reference, str) or not reference.startswith(key + "@") or not PIN.fullmatch(reference):
                error(f"{key} must use a pinned action")
        elif step.get("name") != key or step.get("shell") != "bash" or not isinstance(step.get("run"), str):
            error(f"{key} must be an unconditional Bash step")
    if isinstance(steps[0], dict) and steps[0].get("with") != {"persist-credentials": False}:
        error("preflight must check out the workflow commit without persistent credentials")
    gate_step = steps[2]
    gate_run = gate_step.get("run") if isinstance(gate_step, dict) else None
    commands = [
        "python -m pip --disable-pip-version-check install --only-binary :all: --require-hashes "
        "-r .github/scripts/requirements-preflight.txt",
        "python .github/scripts/check_workflow_gates.py",
        "python .github/scripts/test_workflow_gates.py",
        "python .github/scripts/check_exception_register.py",
        "python .github/scripts/test_policy_checks.py",
    ]
    if has_parity:
        commands.extend([
            "python -m pip --disable-pip-version-check install --only-binary :all: -r tests_parity/requirements.txt",
            "python -m pytest --noconftest -c /dev/null -q tests_parity/test_stock_contract.py",
        ])
    if not isinstance(gate_run, str) or gate_run.splitlines() != commands:
        error("preflight must execute the repository workflow gate checker and its controls")


def check_entry_jobs(name, jobs, has_parity, error):
    if jobs.get("preflight") != {"uses": LINT}:
        error("preflight must be an unconditional same-commit call to workflow-lint.yml")
    required = {
        "validate.yml": KNOWN_VALIDATE_JOBS | ({"parity"} if has_parity else set()),
        "codeql.yml": {"preflight", "scan"},
        "release.yml": {"preflight", "release"},
        "pr-policy.yml": {"preflight", "pr-policy"},
    }[name]
    if required - jobs.keys():
        error(f"required jobs missing: {', '.join(sorted(required - jobs.keys()))}")
    if name == "validate.yml" and has_parity != ("parity" in jobs):
        error("stock parity caller and reusable workflow must be present together")

    for job_id, job in jobs.items():
        if job_id == "preflight":
            continue
        if job.get("needs") not in ("preflight", ["preflight"]):
            error(f"{job_id} must directly need preflight")
        # Every job runs on every push and pull request once preflight passes: no path or draft skips.
        condition = SUCCESS
        is_scan = (name, job_id) in {("validate.yml", "codeql"), ("codeql.yml", "scan")}
        if is_scan:
            condition += f" && {OPT_IN}"
        if not checked_condition(job.get("if"), condition):
            error(f"{job_id} has an unapproved gate condition")
        target = SCAN if is_scan else PARITY if (name, job_id) == ("validate.yml", "parity") and has_parity else None
        if job.get("uses") != target:
            error(f"{job_id} has an unapproved reusable workflow target")
        if "with" in job or "secrets" in job:
            error(f"{job_id} must not take caller inputs or secrets")
        is_release = (name, job_id) == ("release.yml", "release")
        # pr-policy reads the approval comments it checks (check_approval_authors.py); read-only.
        is_policy = (name, job_id) == ("pr-policy.yml", "pr-policy")
        expected_permissions = (SECURITY_WRITE if is_scan else {"contents": "write"} if is_release
                                else POLICY_READ if is_policy else None)
        if job.get("permissions") != expected_permissions:
            error(f"{job_id} changes its approved permissions")


COMPATIBILITY_JOBS = {"preflight", "releases", "official-releases", "table"}
COMPATIBILITY_PROFILES = ["mgdl-default", "mgdl-custom", "mmol-custom"]


def pinned_releases(root):
    """The releases tests_parity/versions.py pins, read without importing the test package."""
    path = root / "tests_parity/versions.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("pinned_versions", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return list(module.RELEASES)


def check_compatibility_jobs(jobs, releases, error):
    """compatibility.yml: preflight first, then every pinned release with every site profile, and a table job
    that needs both. No job widens permissions, takes secrets or calls another workflow."""
    if jobs.keys() != COMPATIBILITY_JOBS:
        error("compatibility must contain exactly preflight, releases, official-releases and table")
        return
    if jobs["preflight"] != {"uses": LINT}:
        error("preflight must be an unconditional same-commit call to workflow-lint.yml")
    for job_id in COMPATIBILITY_JOBS - {"preflight"}:
        job = jobs[job_id]
        if job_id == "table":
            if job.get("needs") != ["preflight", "releases"]:
                error("table must need preflight and releases")
        elif job.get("needs") not in ("preflight", ["preflight"]):
            error(f"{job_id} must need preflight directly")
        if not checked_condition(job.get("if"), SUCCESS):
            error(f"{job_id} has an unapproved gate condition")
        if any(key in job for key in ("permissions", "uses", "with", "secrets")):
            error(f"{job_id} has unapproved permissions, inputs, secrets or another workflow edge")
    matrix = (jobs["releases"].get("strategy") or {}).get("matrix") or {}
    if releases is None or sorted(matrix.get("nightscout") or [], key=str) != sorted(releases, key=str):
        error("releases must run exactly the releases tests_parity/versions.py pins")
    if matrix.get("site") != COMPATIBILITY_PROFILES:
        error(f"releases must run every site profile: {COMPATIBILITY_PROFILES}")
    if set(matrix) != {"nightscout", "site"}:
        error("releases matrix must have only nightscout and site")


def validate(root):
    workflow_dir = root / ".github/workflows"
    if workflow_dir.is_symlink() or not workflow_dir.is_dir():
        return ["missing or symbolic .github/workflows directory"]
    paths = {
        path.name: path for path in workflow_dir.iterdir()
        if path.suffix.lower() in {".yaml", ".yml"}
    }
    errors = []
    triggers = {
        "validate.yml": {
            "push": {"branches": ["main"]},
            "pull_request": {"types": ["opened", "synchronize", "reopened", "ready_for_review"]},
            "schedule": [{"cron": "0 6 * * 1"}],
            "workflow_dispatch": None,
        },
        "workflow-lint.yml": {"workflow_call": None, "workflow_dispatch": None},
        "codeql.yml": {"workflow_dispatch": None},
        "codeql-scan.yml": {"workflow_call": None},
        "release.yml": {"push": {"tags": ["v*"]}},
        "pr-policy.yml": {
            "pull_request": {"types": ["opened", "edited", "synchronize", "reopened", "ready_for_review"]},
        },
    }
    has_parity = "parity.yml" in paths
    if has_parity:
        triggers["parity.yml"] = {"workflow_call": None}
    if "compatibility.yml" in paths:
        # Every push to a branch rebuilds the full compatibility table (owner decision); no schedule or manual run.
        triggers["compatibility.yml"] = {"push": {"branches": ["**"]}}
    errors.extend(f"{name}: missing required workflow" for name in sorted(triggers.keys() - paths.keys()))

    for name, path in sorted(paths.items()):
        def error(message):
            errors.append(f"{name}: {message}")

        if name not in triggers:
            error("unexpected workflow; review and declare its preflight topology")
            continue
        if path.is_symlink() or not path.is_file():
            error("workflow must be a regular file")
            continue
        try:
            workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=WorkflowLoader)
        except (UnicodeError, OSError, TypeError, yaml.YAMLError) as exc:
            mark = getattr(exc, "problem_mark", None)
            error("invalid YAML or duplicate key" + (f" near line {mark.line + 1}" if mark else ""))
            continue
        if not isinstance(workflow, dict) or workflow.keys() - {"name", "on", "permissions", "concurrency", "jobs"}:
            error("unapproved workflow structure")
            continue
        if workflow.get("on") != triggers[name]:
            error("unapproved event configuration")
        if workflow.get("permissions") != ({} if name == "codeql-scan.yml" else READ):
            error("unapproved workflow permissions")
        jobs = workflow.get("jobs")
        if not isinstance(jobs, dict) or not jobs or any(not isinstance(job, dict) for job in jobs.values()):
            error("malformed jobs")
            continue
        for job_id, job in jobs.items():
            steps = job.get("steps", [])
            if not isinstance(steps, list):
                error(f"{job_id} has malformed steps")
                continue
            if "continue-on-error" in job or any(
                isinstance(step, dict) and "continue-on-error" in step for step in steps
            ):
                error(f"{job_id} cannot use continue-on-error")
        if name in {"validate.yml", "release.yml", "codeql.yml", "pr-policy.yml"}:
            check_entry_jobs(name, jobs, has_parity, error)
            continue
        if name == "compatibility.yml":
            check_compatibility_jobs(jobs, pinned_releases(root), error)
            continue
        if name == "workflow-lint.yml":
            if jobs.keys() != {"workflow-lint"}:
                error("preflight must contain one lint job")
            else:
                check_lint_job(jobs["workflow-lint"], error, has_parity)
            continue

        # These workflow_call-only leaves inherit the preflight edge in each
        # caller and can run only in the explicitly reviewed repository paths.
        job_id, filenames, permissions = (
            ("analyze", ["validate.yml", "codeql.yml"], SECURITY_WRITE) if name == "codeql-scan.yml"
            else ("stock", ["validate.yml"], None)
        )
        if jobs.keys() != {job_id}:
            error("reusable workflow must contain only the reviewed job")
            continue
        job = jobs[job_id]
        if job.get("permissions") != permissions or any(key in job for key in ("uses", "needs", "secrets")):
            error(f"{job_id} has unapproved permissions or another workflow edge")
        if not checked_condition(job.get("if"), " || ".join(map(caller, filenames))):
            error(f"{job_id} has an unapproved caller condition")
    return errors


if __name__ == "__main__":
    errors = validate(Path.cwd())
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        sys.exit(1)
    print("Workflow preflight topology passed.")
