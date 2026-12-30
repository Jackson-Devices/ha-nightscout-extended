"""Require one complete Validate attempt, enforce blocking reviews, and guard ruleset templates."""

from __future__ import annotations

from collections.abc import Iterable
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "Jackson-Devices/ha-nightscout-extended"
REPO_ID = 1466675277
ACTIONS_APP_ID = 15368
CODEQL_APP_ID = 57789
GATE = "merge-policy-v1"
GITHUB_DIR = Path(__file__).resolve().parents[1]
RULESETS_DIR = GITHUB_DIR / "rulesets"
POLICY = RULESETS_DIR / "01-medical-ci-hard-floor.json"
REVIEW_POLICY = RULESETS_DIR / "02-review-and-approval.json"
TAG_CREATE_POLICY = RULESETS_DIR / "03-protect-release-tags.json"
TAG_IMMUTABLE_POLICY = RULESETS_DIR / "04-immutable-release-tags.json"
CODEOWNERS = GITHUB_DIR / "CODEOWNERS"

DIRECT = {
    "hassfest",
    "hacs",
    "tests",
    "tests-card",
    "tests-ha",
    "lint",
    "dependency-review",
    "codeql-enabled",
}
DEPENDENCIES = DIRECT | {"preflight", "codeql", "parity"}
LEAVES = DIRECT | {
    "preflight / workflow-lint",
    "parity / stock (mgdl-default)",
    "parity / stock (mgdl-custom)",
    "parity / stock (mmol-custom)",
    "codeql / Analyze (python)",
    "codeql / Analyze (javascript-typescript)",
    "codeql / Analyze (actions)",
}
CHECKS = LEAVES | {GATE, "pr-policy"}
OUTSIDE_PR = "Nothing to compare outside a pull request"
REVIEW_BLOCK = re.compile(r"\btreat (?:it |this )?as (?:a )?changes requested\b", re.I)
CLEAR_BLOCK_RE = re.compile(
    r"^Resolved blocking (?:(?:review|comment|review-comment) )?#([0-9]+) at ([0-9a-f]{40})(?:$|[\s.,;:!\-—(])"
)
TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


def read_api(path: str, paginate: bool = False):
    cmd = [
        "gh",
        "api",
        "--hostname",
        "github.com",
        "--method",
        "GET",
        "--header",
        "Accept: application/vnd.github+json",
        "--header",
        "X-GitHub-Api-Version: 2022-11-28",
    ]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    cmd.append(f"/repos/{REPO}/{path}")
    data = json.loads(subprocess.check_output(cmd, timeout=60))
    if paginate:
        if not isinstance(data, list) or not data or not all(isinstance(page, list) for page in data):
            raise ValueError("invalid paginated response")
        return [item for page in data for item in page]
    return data


def verify_dependencies(needs: dict) -> None:
    if set(needs) != DEPENDENCIES or any(item.get("result") != "success" for item in needs.values()):
        raise ValueError("every direct Validate dependency must succeed")


def verify_jobs(response: dict, run_id: int, attempt: int, sha: str, is_pr: bool) -> None:
    jobs = response["jobs"]
    if len(jobs) != response["total_count"] or len(jobs) != len({job["name"] for job in jobs}):
        raise ValueError("incomplete or duplicate Validate jobs")
    required = {job["name"]: job for job in jobs if job["name"] not in (GATE, "release-proof")}
    if required.keys() != LEAVES:
        raise ValueError(f"unexpected or missing Validate jobs: {sorted(required.keys() ^ LEAVES)}")
    for name, job in required.items():
        if (job["run_id"], job["run_attempt"], job["head_sha"]) != (run_id, attempt, sha):
            raise ValueError(f"wrong attempt or head for {name}")
        if (job["status"], job["conclusion"]) != ("completed", "success") or not job["steps"]:
            raise ValueError(f"unsuccessful or empty job for {name}")
        reviewed = False
        for step in job["steps"]:
            title = step["name"]
            action = title.startswith("Run actions/dependency-review-action@")
            expected = "success"
            if name == "dependency-review":
                if (is_pr and title == OUTSIDE_PR) or (not is_pr and action):
                    expected = "skipped"
                if (is_pr and action) or (not is_pr and title == OUTSIDE_PR):
                    reviewed = True
            if (step["status"], step["conclusion"]) != ("completed", expected):
                raise ValueError(f"unexpected step result for {name}: {title!r} -> {step['conclusion']!r}")
        if name == "dependency-review" and not reviewed:
            raise ValueError("missing applicable dependency review step")


def verify_codeql_check(response: dict, sha: str) -> None:
    """Require GitHub Advanced Security CodeQL check-run on PR head to complete with zero new alerts."""
    runs = [
        run
        for run in response.get("check_runs", [])
        if run.get("name") == "CodeQL"
        and (run.get("app") or {}).get("id") == CODEQL_APP_ID
        and run.get("head_sha") == sha
    ]
    if not runs:
        raise ValueError("missing CodeQL check-run from GitHub Advanced Security for PR head")
    latest = max(runs, key=lambda item: int(item.get("id", 0)))
    if latest.get("status") != "completed" or latest.get("conclusion") != "success":
        raise ValueError(
            "CodeQL check-run did not succeed "
            f"(status={latest.get('status')!r}, conclusion={latest.get('conclusion')!r})"
        )


def verify_subject(event: dict, live: dict, parents: list[str], targets: list[str]) -> str:
    pr = event["pull_request"]
    if live["state"] != "open" or live["number"] != pr["number"]:
        raise ValueError("wrong or closed pull request")
    for side in ("base", "head"):
        old, current = pr[side], live[side]
        if any(old[key] != current[key] for key in ("ref", "sha")) or old["repo"]["id"] != current["repo"]["id"]:
            raise ValueError(f"stale {side} revision")
        if not re.fullmatch("[0-9a-f]{40}", old["sha"]):
            raise ValueError(f"invalid {side} revision")
    base = pr["base"]
    if base["repo"]["id"] != REPO_ID:
        raise ValueError("wrong target repository")
    target = "~DEFAULT_BRANCH" if base["ref"] == live["base"]["repo"]["default_branch"] else "refs/heads/" + base["ref"]
    if target not in targets:
        raise ValueError("add this PR target to the repository ruleset before promotion")
    if parents != [base["sha"], pr["head"]["sha"]]:
        raise ValueError("the tested merge does not have the event base and head as parents")
    return pr["head"]["sha"]


def _body_is_blocking(body: str) -> bool:
    return bool(REVIEW_BLOCK.search(" ".join(re.sub(r"[*_\x60]", "", body).split())))


def blocking_reviews(
    reviews: list[dict],
    sha: str,
    *,
    issue_comments: Iterable[dict] = (),
    review_comments: Iterable[dict] = (),
) -> tuple[list[int], list[int]]:
    """Read reviews, inline review comments, and PR issue comments chronologically.

    A fresh commit alone clears nothing. Blocking markers in comment reviews, inline
    diff comments, or PR issue comments from repository owners/members/collaborators
    persist until the same author explicitly clears the item ID at the exact head SHA.
    """
    formal: set[int] = set()
    comments: dict[int, int] = {}

    timeline: list[tuple[str, int, str, dict]] = []
    seq = 0
    for review in reviews:
        timeline.append((str(review.get("submitted_at") or ""), seq, "review", review))
        seq += 1
    for rc in review_comments:
        timeline.append((str(rc.get("created_at") or ""), seq, "review_comment", rc))
        seq += 1
    for ic in issue_comments:
        timeline.append((str(ic.get("created_at") or ""), seq, "issue_comment", ic))
        seq += 1

    # Preserve input order when timestamps are absent (e.g. legacy unit-test fixtures).
    if any(ts for ts, _, _, _ in timeline):
        timeline.sort(key=lambda item: (item[0], item[1]))

    for _, _, kind, entry in timeline:
        author = entry["user"]["id"]
        if kind == "review":
            state = entry["state"]
            if state == "CHANGES_REQUESTED":
                formal.add(author)
            elif state == "APPROVED":
                formal.discard(author)
            if state != "COMMENTED" or entry.get("author_association") not in TRUSTED_ASSOCIATIONS:
                continue
            body = (entry.get("body") or "").strip()
            if _body_is_blocking(body):
                comments[entry["id"]] = author
            clear = CLEAR_BLOCK_RE.match(body)
            if clear and clear[2] == sha == entry.get("commit_id") and comments.get(int(clear[1])) == author:
                del comments[int(clear[1])]
        else:
            if entry.get("author_association") not in TRUSTED_ASSOCIATIONS:
                continue
            body = (entry.get("body") or "").strip()
            if _body_is_blocking(body):
                comments[entry["id"]] = author
            clear = CLEAR_BLOCK_RE.match(body)
            if not clear or clear[2] != sha or comments.get(int(clear[1])) != author:
                continue
            if kind == "review_comment" and entry.get("commit_id") != sha:
                continue
            del comments[int(clear[1])]
    return sorted(formal), sorted(comments)


def _verify_ruleset_docs(docs: dict[str, dict]) -> None:
    """Validate the 4 ruleset documents (committed templates or live GitHub rulesets)."""
    hard = docs["01-medical-ci-hard-floor.json"]
    if (hard.get("target"), hard.get("enforcement"), hard.get("bypass_actors")) != ("branch", "active", []):
        raise ValueError("01-medical-ci-hard-floor.json must be an active branch ruleset with zero bypass actors")
    if hard.get("conditions", {}).get("ref_name") != {"include": ["~DEFAULT_BRANCH"], "exclude": []}:
        raise ValueError("01-medical-ci-hard-floor.json must target ~DEFAULT_BRANCH with no exclusions")
    hard_rules = {item["type"]: item.get("parameters") for item in hard.get("rules", [])}
    required_hard_rules = {"deletion", "non_fast_forward", "pull_request", "required_status_checks", "code_scanning"}
    if not required_hard_rules <= hard_rules.keys():
        raise ValueError("01-medical-ci-hard-floor.json is missing required hard-floor rules")
    pr_rule = hard_rules["pull_request"] or {}
    if not pr_rule.get("required_review_thread_resolution"):
        raise ValueError("01-medical-ci-hard-floor.json must require review thread resolution")
    status_rule = hard_rules["required_status_checks"] or {}
    if not status_rule.get("strict_required_status_checks_policy") or status_rule.get("do_not_enforce_on_create"):
        raise ValueError("01-medical-ci-hard-floor.json must enforce strict up-to-date status checks")
    actual_checks = {
        (item["context"], item["integration_id"]) for item in status_rule.get("required_status_checks", [])
    }
    expected_checks = {(name, ACTIONS_APP_ID) for name in CHECKS}
    if len(status_rule.get("required_status_checks", [])) != len(CHECKS) or actual_checks != expected_checks:
        raise ValueError("01-medical-ci-hard-floor.json checks do not match CHECKS pinned to GitHub Actions")
    code_scanning = (hard_rules["code_scanning"] or {}).get("code_scanning_tools")
    if code_scanning != [
        {"tool": "CodeQL", "security_alerts_threshold": "all", "alerts_threshold": "errors_and_warnings"}
    ]:
        raise ValueError("01-medical-ci-hard-floor.json must enforce CodeQL all-security and errors_and_warnings")

    review = docs["02-review-and-approval.json"]
    if (review.get("target"), review.get("enforcement")) != ("branch", "active"):
        raise ValueError("02-review-and-approval.json must be an active branch ruleset")
    if review.get("bypass_actors") != [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}]:
        raise ValueError("02-review-and-approval.json must allow Repository Admin pull_request-only bypass")
    if review.get("conditions", {}).get("ref_name") != {"include": ["~DEFAULT_BRANCH"], "exclude": []}:
        raise ValueError("02-review-and-approval.json must target ~DEFAULT_BRANCH with no exclusions")
    review_rules = {item["type"]: item.get("parameters") for item in review.get("rules", [])}
    review_pr = review_rules.get("pull_request") or {}
    if (
        review_pr.get("required_approving_review_count", 0) < 1
        or not review_pr.get("dismiss_stale_reviews_on_push")
        or not review_pr.get("require_code_owner_review")
        or not review_pr.get("require_last_push_approval")
        or not review_pr.get("required_review_thread_resolution")
    ):
        raise ValueError(
            "02-review-and-approval.json must require 1 code-owner approval, "
            "last-push approval, dismiss stale, and thread resolution"
        )

    tag_create = docs["03-protect-release-tags.json"]
    if (tag_create.get("target"), tag_create.get("enforcement")) != ("tag", "active"):
        raise ValueError("03-protect-release-tags.json must be an active tag ruleset")
    if tag_create.get("bypass_actors") != [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]:
        raise ValueError("03-protect-release-tags.json must restrict v* tag creation to Repository Admin")
    if tag_create.get("conditions", {}).get("ref_name") != {"include": ["refs/tags/v*"], "exclude": []}:
        raise ValueError("03-protect-release-tags.json must target refs/tags/v*")
    if {item["type"] for item in tag_create.get("rules", [])} != {"creation"}:
        raise ValueError("03-protect-release-tags.json must enforce tag creation restriction")

    tag_immutable = docs["04-immutable-release-tags.json"]
    if (tag_immutable.get("target"), tag_immutable.get("enforcement"), tag_immutable.get("bypass_actors")) != (
        "tag",
        "active",
        [],
    ):
        raise ValueError("04-immutable-release-tags.json must be an active zero-bypass tag ruleset")
    if tag_immutable.get("conditions", {}).get("ref_name") != {"include": ["refs/tags/v*"], "exclude": []}:
        raise ValueError("04-immutable-release-tags.json must target refs/tags/v*")
    if {item["type"] for item in tag_immutable.get("rules", [])} != {"update", "deletion", "non_fast_forward"}:
        raise ValueError("04-immutable-release-tags.json must block update, deletion, and non_fast_forward")


def verify_ruleset_templates(root: Path | None = None) -> None:
    """Verify the committed ruleset JSON suite and CODEOWNERS match the enforced CI policy."""
    github_dir = (root / ".github") if root is not None else GITHUB_DIR
    rulesets_dir = github_dir / "rulesets"

    expected_files = {
        "01-medical-ci-hard-floor.json",
        "02-review-and-approval.json",
        "03-protect-release-tags.json",
        "04-immutable-release-tags.json",
    }
    actual_files = {path.name for path in rulesets_dir.glob("*.json")}
    if actual_files != expected_files:
        raise ValueError(f"unexpected ruleset files: {sorted(actual_files ^ expected_files)}")

    docs = {
        name: json.loads((rulesets_dir / name).read_text(encoding="utf-8"))
        for name in sorted(expected_files)
    }
    _verify_ruleset_docs(docs)

    codeowners_path = github_dir / "CODEOWNERS"
    if not codeowners_path.is_file():
        raise ValueError("missing .github/CODEOWNERS")
    owner_lines = [
        line.strip()
        for line in codeowners_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if "* @Jackson-Devices" not in owner_lines:
        raise ValueError(".github/CODEOWNERS must assign default ownership to @Jackson-Devices")


def verify_live_rulesets(fetch_api=read_api, root: Path | None = None) -> None:
    """Verify live GitHub repository rulesets match the committed 4-ruleset policy."""
    verify_ruleset_templates(root)
    github_dir = (root / ".github") if root is not None else GITHUB_DIR
    rulesets_dir = github_dir / "rulesets"
    expected_by_name = {
        json.loads((rulesets_dir / fname).read_text(encoding="utf-8"))["name"]: fname
        for fname in (
            "01-medical-ci-hard-floor.json",
            "02-review-and-approval.json",
            "03-protect-release-tags.json",
            "04-immutable-release-tags.json",
        )
    }
    summaries = fetch_api("rulesets", paginate=True)
    by_name = {entry["name"]: entry for entry in summaries}
    if set(by_name) != set(expected_by_name):
        raise ValueError(
            f"live rulesets differ from committed templates: "
            f"expected={sorted(expected_by_name)}, live={sorted(by_name)}"
        )
    live_docs: dict[str, dict] = {}
    for ruleset_name, filename in expected_by_name.items():
        detail = fetch_api(f"rulesets/{by_name[ruleset_name]['id']}")
        live_docs[filename] = detail
    _verify_ruleset_docs(live_docs)


def _read_codeql_with_wait(sha: str) -> dict:
    """Wait briefly if GitHub Advanced Security is still publishing the CodeQL check-run."""
    last_response: dict = {"check_runs": []}
    for attempt in range(4):
        last_response = read_api(f"commits/{sha}/check-runs?check_name=CodeQL&per_page=100")
        runs = [
            run
            for run in last_response.get("check_runs", [])
            if run.get("name") == "CodeQL" and (run.get("app") or {}).get("id") == CODEQL_APP_ID
        ]
        if runs and max(runs, key=lambda item: int(item.get("id", 0))).get("status") == "completed":
            return last_response
        if attempt < 3:
            time.sleep(10)
    return last_response


def main() -> None:
    if sys.argv[1:] == ["rulesets"]:
        verify_ruleset_templates()
        print("All 4 ruleset templates and CODEOWNERS match the enforced policy.")
        return
    if sys.argv[1:] == ["live-rulesets"]:
        verify_live_rulesets()
        print("All 4 live GitHub rulesets match the committed templates and enforced policy.")
        return

    env = os.environ
    if env["GITHUB_REPOSITORY"] != REPO or int(env["GITHUB_REPOSITORY_ID"]) != REPO_ID:
        raise ValueError("wrong repository")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    trigger = env["GITHUB_EVENT_NAME"]
    sha = env["GITHUB_SHA"]
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != sha:
        raise ValueError("checkout differs from the event commit")
    is_pr = trigger in {"pull_request", "pull_request_review"}
    number = 0
    if is_pr:
        number = int(event["pull_request"]["number"])
        live = read_api(f"pulls/{number}")
        header = subprocess.check_output(["git", "cat-file", "commit", "HEAD"]).split(b"\n\n", 1)[0]
        parents = [line[7:].decode("ascii") for line in header.splitlines() if line.startswith(b"parent ")]
        targets = json.loads(POLICY.read_text(encoding="utf-8"))["conditions"]["ref_name"]["include"]
        sha = verify_subject(event, live, parents, targets)
        print(f"PR #{number}, base {parents[0]}, head {sha}, tested merge {env['GITHUB_SHA']}")
    elif trigger not in {"push", "workflow_dispatch", "schedule"}:
        raise ValueError("unexpected event")

    if sys.argv[1:] == ["reviews"] and is_pr:
        reviews = read_api(f"pulls/{number}/reviews?per_page=100", paginate=True)
        review_comments = read_api(f"pulls/{number}/comments?per_page=100", paginate=True)
        issue_comments = read_api(f"issues/{number}/comments?per_page=100", paginate=True)
        formal, comments = blocking_reviews(
            reviews, sha, issue_comments=issue_comments, review_comments=review_comments
        )
        if formal or comments:
            raise ValueError(f"blocking reviewer IDs {formal}, blocking comment IDs {comments}")
        print(
            f"Checked {len(reviews)} reviews, {len(review_comments)} inline comments, "
            f"and {len(issue_comments)} issue comments on PR #{number}."
        )
    elif sys.argv[1:] == ["validate"] and trigger != "pull_request_review":
        verify_ruleset_templates()
        verify_dependencies(json.loads(env["VALIDATE_NEEDS"]))
        run_id, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
        response = read_api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        verify_jobs(response, run_id, attempt, sha, is_pr)
        if is_pr:
            verify_codeql_check(_read_codeql_with_wait(sha), sha)
        print(f"{GATE} passed for {sha}. All {len(LEAVES)} jobs succeeded in run {run_id}, attempt {attempt}.")
    else:
        raise ValueError("invalid policy mode")


if __name__ == "__main__":
    main()
