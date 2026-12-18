"""Check the repository's Actions entry points and mandatory preflight edges."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml


BOOL_TAG = "tag:yaml.org,2002:bool"
PIN = re.compile(r"[^@]+@[0-9a-f]{40}")
LINT = "./.github/workflows/workflow-lint.yml"
SCAN = "./.github/workflows/codeql-scan.yml"
PARITY = "./.github/workflows/parity.yml"
SUCCESS = "needs.preflight.result == 'success'"
OPT_IN = "vars.CODEQL_ADVANCED_ENABLED == 'true'"
READ = {"contents": "read"}
SECURITY_WRITE = {**READ, "security-events": "write"}
FORK = "Jackson-Devices/ha-nightscout-extended"
VALIDATE_PATH = ".github/workflows/validate.yml"
MAIN = "main"
RELEASE_EVENTS = {"push", "workflow_dispatch"}
RELEASE_BRANCH_CONDITION = (
    "github.ref == 'refs/heads/main' && "
    "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')"
)
RELEASE_READY_CONDITION = f"{SUCCESS} && needs.evidence.result == 'success'"
FORK_CONDITION = f"{SUCCESS} && github.repository == '{FORK}'"
ACTION_READ = {**READ, "actions": "read"}
MERGE_GATE = "merge-policy-v1"
VALIDATE_GATES = {
    MERGE_GATE,
    "preflight", "hassfest", "hacs", "tests", "tests-card", "tests-ha",
    "qualification", "lint", "dependency-review", "codeql-enabled", "codeql", "parity",
}
SITES = ["mgdl-default", "mgdl-custom", "mmol-custom"]
MAIN_CALENDAR_SHA = "f0e1f7bda4abdb8e333de0375c97d5e7ce49af5f"
LANGUAGES = ["python", "javascript-typescript", "actions"]
BRANCH_PROOF = "release-proof"
HA_INVENTORY = "python -B tools/quality/check_ha_rules.py --mode inventory"
HA_READINESS = "python -B tools/quality/check_ha_rules.py --mode readiness"
HA_RULES_CONTROLS = "python -B -m unittest discover -s tools/quality -p test_ha_rules.py"
INSTALL_PREFLIGHT = (
    "python -m pip --disable-pip-version-check install --only-binary :all: --require-hashes "
    "-r .github/scripts/requirements-preflight.txt"
)
HA_ENV = '"$RUNNER_TEMP/ha-toolchain/bin/python"'
HA_INSTALL = (
    'uv venv --python 3.14 "$RUNNER_TEMP/ha-toolchain"\n'
    f'uv pip install --python {HA_ENV} -r tests_ha/requirements.txt -r tools/quality/requirements-ha-toolchain.txt'
)
TYPING_AFTER_INSTALL = "!cancelled() && steps.ha_toolchain.outcome == 'success'"
CURRENT_PARITY = (
    "set +e\n"
    'PARITY_SUBJECT=current PARITY_REQUIRE_V3=1 PARITY_REPORT="$RUNNER_TEMP/parity-report/current.json" \\\n'
    '  "$RUNNER_TEMP/parity-venv/bin/python" -m pytest tests_parity --ignore=tests_parity/test_stock_contract.py \\\n'
    "  -c tests_parity/pytest.ini -p no:cacheprovider --show-capture=no --tb=short -v \\\n"
    '  --junitxml="$RUNNER_TEMP/parity-current.xml"\n'
    'status=$?\n'
    'if [ "$status" -eq 0 ]; then\n'
    '  python3 tools/quality/required_cases.py parity "$RUNNER_TEMP/parity-current.xml"\n'
    '  status=$?\n'
    'fi\n'
    'echo "$status" > "$RUNNER_TEMP/current-exit"'
)
RELEASE_CHECK = (
    'commit=$(git rev-parse --verify HEAD)\n'
    'test "$commit" = "$(git rev-parse --verify "$GITHUB_SHA^{commit}")"\n'
    f'{HA_READINESS} --validate-sha "$commit"'
)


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
    if any(isinstance(step, dict) and set(step) - {"uses", "with", "name", "shell", "run"} for step in steps):
        error("preflight steps have unapproved options")
    gate_step = steps[2]
    gate_run = gate_step.get("run") if isinstance(gate_step, dict) else None
    commands = [
        INSTALL_PREFLIGHT,
        "python .github/scripts/check_workflow_gates.py",
        "python .github/scripts/test_workflow_gates.py",
        "python .github/scripts/test_merge_policy.py",
        "python -B -m unittest tools.qualification.test_eligibility",
        "python -B .github/scripts/test_acceptance_v2.py",
        "python .github/scripts/check_exception_register.py",
        "python .github/scripts/test_policy_checks.py",
        "python -B -m unittest tools.qualification.test_evidence",
        "python -B -m unittest tools.qualification.test_runner tools.qualification.test_acceptance.QueueAcceptanceTest",
        HA_INVENTORY,
        HA_RULES_CONTROLS,
    ]
    if has_parity:
        commands.extend([
            "python -m pip --disable-pip-version-check install --only-binary :all: -r tests_parity/requirements.txt",
            "python -m pytest --noconftest -c /dev/null -q tests_parity/test_stock_contract.py",
        ])
    if not isinstance(gate_run, str) or gate_run.splitlines() != commands:
        error("preflight must execute the repository workflow gate checker and its controls")


def check_entry_jobs(name, jobs, error):
    if jobs.get("preflight") != {"uses": LINT}:
        error("preflight must be an unconditional same-commit call to workflow-lint.yml")
    required = {
        "validate.yml": VALIDATE_GATES | {BRANCH_PROOF},
        "codeql.yml": {"preflight", "scan"},
        "release.yml": {"preflight", "evidence", "release"},
        "pr-policy.yml": {"preflight", "acceptance-cases", "pr-policy", "acceptance-v2"},
        "acceptance-landing.yml": {"preflight", "verify-landing"},
    }[name]
    if required - jobs.keys():
        error(f"required jobs missing: {', '.join(sorted(required - jobs.keys()))}")

    for job_id, job in jobs.items():
        if job_id == "preflight":
            continue
        condition = SUCCESS
        expected_permissions = None
        is_scan = (name, job_id) in {("validate.yml", "codeql"), ("codeql.yml", "scan")}
        if is_scan:
            condition += f" && {OPT_IN}"
            expected_permissions = SECURITY_WRITE
        target = SCAN if is_scan else PARITY if (name, job_id) == ("validate.yml", "parity") else None
        if (name, job_id) == ("validate.yml", MERGE_GATE):
            condition = "always()"
            expected_permissions = {**ACTION_READ, "pull-requests": "read"}
            check_merge_gate(job, error)
        elif (name, job_id) == ("pr-policy.yml", "pr-policy"):
            if job.get("needs") != ["preflight", "acceptance-cases"]:
                error("pr-policy must require preflight and acceptance cases")
            condition = "always()"
            expected_permissions = {**ACTION_READ, "checks": "read", "pull-requests": "read"}
        elif (name, job_id) == ("pr-policy.yml", "acceptance-v2"):
            condition = "always()"
            if job.get("needs") != ["preflight", "acceptance-cases", "pr-policy"]:
                error("acceptance-v2 requires all three verdicts")
        elif (name, job_id) == ("acceptance-landing.yml", "verify-landing"):
            condition = SUCCESS + " && github.event.pull_request.merged == true"
            expected_permissions = {**READ, "pull-requests": "read"}
        elif (name, job_id) == ("validate.yml", BRANCH_PROOF):
            needs = job.get("needs")
            if not isinstance(needs, list) or sorted(needs, key=str) != sorted(jobs.keys() - {BRANCH_PROOF}):
                error("release-proof must require every Validate job")
            condition = RELEASE_BRANCH_CONDITION
            check_release_proof(job, error)
        elif (name, job_id) == ("release.yml", "release"):
            if job.get("needs") != ["preflight", "evidence"]:
                error("release must directly need preflight and evidence")
            condition = RELEASE_READY_CONDITION
            expected_permissions = {"contents": "write"}
        else:
            if job.get("needs") not in ("preflight", ["preflight"]):
                error(f"{job_id} must directly need preflight")
            if (name, job_id) == ("release.yml", "evidence"):
                condition = FORK_CONDITION
                expected_permissions = ACTION_READ
                check_release_evidence_job(job, error)
        if not checked_condition(job.get("if"), condition):
            error(f"{job_id} has an unapproved gate condition")
        if job.get("uses") != target:
            error(f"{job_id} has an unapproved reusable workflow target")
        if "with" in job or "secrets" in job:
            error(f"{job_id} must not take caller inputs or secrets")
        if job.get("permissions") != expected_permissions:
            error(f"{job_id} changes its approved permissions")

    if name == "validate.yml":
        check_validate_commands(jobs, error)


def check_merge_gate(job, error):
    needs = job.get("needs")
    if not isinstance(needs, list) or sorted(needs, key=str) != sorted(VALIDATE_GATES - {MERGE_GATE}):
        error("merge policy must depend on every Validate input")
    steps = job.get("steps")
    env = {"GH_TOKEN": expression("github.token"), "VALIDATE_NEEDS": expression("toJSON(needs)")}
    if (
        set(job) != {"needs", "if", "permissions", "runs-on", "timeout-minutes", "steps"}
        or job.get("runs-on") != "ubuntu-24.04" or job.get("timeout-minutes") != 3
        or not isinstance(steps, list) or len(steps) != 2
        or not is_pinned_step(steps[0], "actions/checkout", {"persist-credentials": False})
        or not has_exact_run(steps[1:], "python3 -I .github/scripts/merge_policy.py validate", env=env)
    ):
        error("merge policy must verify the full attempt against the checked-out event")


# The two small trusted entry points are byte-pinned after newline normalisation.
# Review every command, trigger, permission, checkout SHA and guard before rotating these pins.
ACCEPTANCE_WORKFLOWS = {
    "pr-policy.yml": "d8fb578a1559f77d265088716fbf967b51f4a477f758f26002f8440f627d423a",
    "acceptance-landing.yml": "f635ce207695c1c6fdb37e2a214233057f591bac0efeec583ad3b7634996b14e",
}


def check_release_proof(job, error):
    if (
        set(job) != {"needs", "if", "runs-on", "timeout-minutes", "steps"}
        or job.get("runs-on") != "ubuntu-24.04"
        or job.get("timeout-minutes") != 2
        or job.get("steps") != [{"run": 'echo "All required Validate jobs succeeded on main."'}]
    ):
        error("release-proof has an unapproved structure")


def is_pinned_step(step, action, inputs=None):
    expected_keys = {"uses"} if inputs is None else {"uses", "with"}
    if not isinstance(step, dict) or set(step) != expected_keys or step.get("with") != inputs:
        return False
    reference = step["uses"]
    return isinstance(reference, str) and reference.startswith(action + "@") and PIN.fullmatch(reference)


def has_exact_run(steps, command, **options):
    return any(
        isinstance(step, dict)
        and {key: value.rstrip() if key == "run" and isinstance(value, str) else value
             for key, value in step.items() if key != "name"} == {"run": command, **options}
        for step in steps
    )


def check_release_evidence_job(job, error):
    steps = job.get("steps")
    if (
        set(job) != {"needs", "if", "runs-on", "timeout-minutes", "permissions", "steps"}
        or job.get("runs-on") != "ubuntu-24.04"
        or job.get("timeout-minutes") != 5
        or not isinstance(steps, list)
        or len(steps) != 4
        or not is_pinned_step(steps[0], "actions/checkout", {"persist-credentials": False})
        or not is_pinned_step(steps[1], "actions/setup-python", {"python-version": "3.14", "cache": ""})
        or not has_exact_run(steps[2:3], INSTALL_PREFLIGHT)
        or not has_exact_run(steps[3:4], RELEASE_CHECK, env={"GH_TOKEN": expression("github.token")})
    ):
        error("evidence has an unapproved release check")


def require_command(jobs, job_id, command, error):
    steps = jobs.get(job_id, {}).get("steps")
    if not isinstance(steps, list) or not has_exact_run(steps, command):
        error(f"{job_id} missing mandatory command: {command}")


def check_validate_commands(jobs, error):
    require_command(
        jobs, "tests", "uv run --python 3.13 --with-requirements tests/requirements.txt pytest tests -q", error
    )
    require_command(jobs, "tests-card", "node --test tests_js/*.test.mjs", error)
    for job_id, action, inputs in (
        ("hassfest", "home-assistant/actions/hassfest", None),
        ("hacs", "hacs/action", {"category": "integration", "comment": False}),
    ):
        steps = jobs.get(job_id, {}).get("steps")
        if not isinstance(steps, list) or not any(is_pinned_step(step, action, inputs) for step in steps):
            error(f"{job_id} missing its mandatory pinned validator")
    qualification = jobs.get("qualification", {})
    steps = qualification.get("steps")
    if (
        set(qualification) != {"needs", "if", "runs-on", "timeout-minutes", "steps"}
        or qualification.get("runs-on") != "ubuntu-24.04"
        or qualification.get("timeout-minutes") != 15
        or not isinstance(steps, list) or len(steps) != 5
        or not is_pinned_step(steps[0], "actions/checkout", {"persist-credentials": False})
        or not is_pinned_step(steps[1], "actions/setup-python", {"python-version": "3.13\n3.14", "cache": ""})
        or not is_pinned_step(steps[2], "actions/setup-node", {"node-version": 24, "package-manager-cache": False})
        or not is_pinned_step(steps[3], "astral-sh/setup-uv", {"prune-cache": True})
        or not has_exact_run(steps[4:], "python -B -m tools.qualification.gate")
    ):
        error("qualification must run the complete qualification suite with the pinned setup")
    ha = jobs.get("tests-ha", {})
    steps = ha.get("steps")
    if not isinstance(steps, list) or len(steps) != 5:
        error("tests-ha must set up its checked-out toolchain and enforce coverage and typing")
        return
    if (
        set(ha) != {"needs", "if", "runs-on", "timeout-minutes", "steps"}
        or not is_pinned_step(steps[0], "actions/checkout", {"persist-credentials": False})
        or not is_pinned_step(steps[1], "astral-sh/setup-uv", {"prune-cache": True})
        or not has_exact_run(steps[2:3], HA_INSTALL, id="ha_toolchain")
    ):
        error("tests-ha has an unapproved toolchain setup")
    if not has_exact_run(steps[3:4], f"{HA_ENV} tools/quality/ha_toolchain.py coverage --enforce"):
        error("tests-ha missing mandatory enforced coverage")
    if not has_exact_run(
        steps[4:5], f"{HA_ENV} tools/quality/ha_toolchain.py typing --enforce",
        **{"if": expression(TYPING_AFTER_INSTALL)},
    ):
        error("tests-ha missing mandatory enforced typing")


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
        "acceptance-landing.yml": {"pull_request": {"types": ["closed"]}},
        "pr-policy.yml": {
            "pull_request_review": {"types": ["submitted", "edited", "dismissed"]},
            "pull_request": {"types": ["opened", "edited", "synchronize", "reopened", "ready_for_review"]},
        },
    }
    has_parity = "parity.yml" in paths
    triggers["parity.yml"] = {"workflow_call": None}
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
            raw = path.read_text(encoding="utf-8")
            if name in ACCEPTANCE_WORKFLOWS and hashlib.sha256(raw.encode()).hexdigest() != ACCEPTANCE_WORKFLOWS[name]:
                error("pr-policy must enforce preflight, template and blocking reviews with pinned acceptance gates")
            workflow = yaml.load(raw, Loader=WorkflowLoader)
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
        if name in {"validate.yml", "release.yml", "codeql.yml", *ACCEPTANCE_WORKFLOWS}:
            check_entry_jobs(name, jobs, error)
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
        strategy = job.get("strategy")
        expected_matrix = {"language": LANGUAGES} if job_id == "analyze" else {"site": SITES}
        if not isinstance(strategy, dict) or strategy.get("matrix") != expected_matrix:
            error(f"{job_id} must run every reviewed matrix entry")
        steps = job.get("steps")
        if job_id == "stock" and (
            not isinstance(steps, list) or not has_exact_run(steps, CURRENT_PARITY)
            or not has_exact_run(steps, 'exit "$(cat "$RUNNER_TEMP/current-exit")"')
        ):
            error("stock must run the mandatory current-product parity suite and propagate failures")
        if job_id == "stock" and (
            not isinstance(steps, list) or not any(
                isinstance(step, dict) and is_pinned_step(
                    {key: value for key, value in step.items() if key != "name"},
                    "actions/checkout",
                    {"ref": MAIN_CALENDAR_SHA, "path": ".parity-main", "persist-credentials": False},
                ) for step in steps
            ) or job.get("env", {}).get("PARITY_MAIN_ROOT") != expression("github.workspace") + "/.parity-main"
        ):
            error("stock must check out the exact reviewed main calendar reference without credentials")
        if job_id == "analyze" and (
            not isinstance(steps, list) or len(steps) != 3
            or not is_pinned_step(steps[1], "github/codeql-action/init", {
                "languages": expression("matrix.language"), "build-mode": "none", "queries": "security-extended",
            })
            or not is_pinned_step(
                steps[2], "github/codeql-action/analyze", {"category": "/language:" + expression("matrix.language")}
            )
        ):
            error("analyze must initialize and run every mandatory CodeQL scan")
    return errors


def verify_release_validation(runs, jobs_for_attempt, repository_id, sha):
    trusted_paths = {VALIDATE_PATH, f"{VALIDATE_PATH}@main", f"{VALIDATE_PATH}@refs/heads/main"}
    trusted_runs = [
        run for run in runs
        if run.get("path") in trusted_paths
        and run.get("event") in RELEASE_EVENTS
        and run.get("head_branch") == MAIN
        and run.get("head_sha") == sha
        and (run.get("repository") or {}).get("id") == repository_id
        and (run.get("head_repository") or {}).get("id") == repository_id
    ]
    if not trusted_runs:
        raise ValueError("no trusted Validate push or dispatch on main for this repository and tag commit")
    # Evaluate the newest eligible run, including when it is pending or failed.
    if any(type(run.get("run_number")) is not int or run["run_number"] < 1 for run in trusted_runs):
        raise ValueError("invalid trusted Validate run number")
    run = max(trusted_runs, key=lambda entry: entry["run_number"])
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise ValueError("latest trusted Validate run is not a completed success")
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
        raise ValueError("invalid Validate run or attempt identifier")
    jobs = jobs_for_attempt(run_id, attempt)
    labels = [
        {"preflight / workflow-lint", "workflow-lint"},
        *({job_id} for job_id in sorted((VALIDATE_GATES | {BRANCH_PROOF}) - {"preflight", "codeql", "parity"})),
        *({f"parity / stock ({site})", f"stock ({site})"} for site in SITES),
        *({f"codeql / Analyze ({language})", f"Analyze ({language})"} for language in LANGUAGES),
    ]
    for choices in labels:
        matching = [job for job in jobs if job.get("name") in choices]
        if len(matching) != 1:
            raise ValueError(f"missing or ambiguous Validate job evidence for {sorted(choices)[0]}")
    if any(
        job.get("status") != "completed" or job.get("conclusion") != "success"
        or job.get("run_id") != run_id or job.get("head_sha") != sha
        for job in jobs
    ):
        raise ValueError("Validate job evidence contains skipped, stale or unsuccessful results")
    return run_id, attempt


def github_rows(endpoint, key, query=()):
    result = subprocess.run(
        [
            "gh", "api", "--method", "GET", "--paginate", "--slurp",
            "--header", "Accept: application/vnd.github+json",
            "--header", "X-GitHub-Api-Version: 2022-11-28",
            endpoint, "-F", "per_page=100", *query,
        ],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise ValueError("could not read the GitHub Actions evidence API")
    pages = json.loads(result.stdout)
    rows = [row for page in pages for row in page[key]]
    if not pages or len(rows) < pages[0]["total_count"]:
        raise ValueError("incomplete GitHub Actions evidence response")
    return rows


def require_release_validation(sha):
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    repository_id = int(os.environ.get("GITHUB_REPOSITORY_ID", "0"))
    if repository.casefold() != FORK.casefold() or repository_id < 1 or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("expected the designated release repository and a full tag commit SHA")
    base = f"/repos/{repository}/actions"
    runs = github_rows(f"{base}/workflows/validate.yml/runs", "workflow_runs", ("-f", f"head_sha={sha}"))

    def jobs_for_attempt(run_id, attempt):
        return github_rows(f"{base}/runs/{run_id}/attempts/{attempt}/jobs", "jobs")

    run_id, attempt = verify_release_validation(runs, jobs_for_attempt, repository_id, sha)
    print(f"Validate run {run_id}, attempt {attempt}, proves release commit {sha}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-sha", help="require trusted Validate evidence for a tag commit")
    args = parser.parse_args()
    if args.release_sha is not None:
        try:
            require_release_validation(args.release_sha)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # API output and authentication data never enter workflow logs.
            message = str(error) if type(error) is ValueError else "unusable GitHub Actions evidence"
            print(f"Release blocked: {message}", file=sys.stderr)
            return 1
        return 0

    errors = validate(Path.cwd())
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print("Workflow preflight topology passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
