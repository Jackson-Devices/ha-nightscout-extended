"""Require one complete Validate attempt and enforce the project's blocking reviews."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = "Jackson-Devices/ha-nightscout-extended"
REPO_ID = 1466675277
GATE = "merge-policy-v1"
POLICY = Path(__file__).resolve().parents[1] / "rulesets" / f"{GATE}.json"
DIRECT = {
    "hassfest", "hacs", "tests", "tests-card", "tests-ha", "qualification", "lint",
    "dependency-review", "codeql-enabled",
}
DEPENDENCIES = DIRECT | {"preflight", "codeql", "parity"}
LEAVES = DIRECT | {
    "preflight / workflow-lint",
    "parity / stock (mgdl-default)", "parity / stock (mgdl-custom)", "parity / stock (mmol-custom)",
    "codeql / Analyze (python)", "codeql / Analyze (javascript-typescript)", "codeql / Analyze (actions)",
}
CHECKS = LEAVES | {GATE, "pr-policy"}
OUTSIDE_PR = "Nothing to compare outside a pull request"
REVIEW_BLOCK = re.compile(r"\btreat (?:it |this )?as (?:a )?changes requested\b", re.I)


def read_api(path, paginate=False):
    cmd = ["gh", "api", "--hostname", "github.com", "--method", "GET"]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    cmd.append(f"/repos/{REPO}/{path}")
    data = json.loads(subprocess.check_output(cmd, timeout=60))
    if paginate:
        if not isinstance(data, list) or not data or not all(isinstance(page, list) for page in data):
            raise ValueError("invalid paginated response")
        return [item for page in data for item in page]
    return data


def verify_dependencies(needs):
    if set(needs) != DEPENDENCIES or any(item["result"] != "success" for item in needs.values()):
        raise ValueError("every direct Validate dependency must succeed")


def verify_jobs(response, run_id, attempt, sha, is_pr):
    jobs = response["jobs"]
    if len(jobs) != response["total_count"] or len(jobs) != len({job["name"] for job in jobs}):
        raise ValueError("incomplete or duplicate Validate jobs")
    required = {job["name"]: job for job in jobs if job["name"] not in (GATE, "release-proof")}
    if required.keys() != LEAVES:
        raise ValueError("unexpected or missing Validate jobs")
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
                raise ValueError(f"unexpected step result for {name}")
        if name == "dependency-review" and not reviewed:
            raise ValueError("missing applicable dependency review step")


def verify_subject(event, live, parents, targets):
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


def blocking_reviews(reviews, sha):
    """Read GitHub's chronological review list. A fresh commit alone clears nothing."""
    formal = set()
    comments = {}
    for review in reviews:
        state = review["state"]
        author = review["user"]["id"]
        if state == "CHANGES_REQUESTED":
            formal.add(author)
        elif state == "APPROVED":
            formal.discard(author)
        if state != "COMMENTED" or review["author_association"] not in {"OWNER", "MEMBER", "COLLABORATOR"}:
            continue
        body = (review["body"] or "").strip()
        if REVIEW_BLOCK.search(" ".join(re.sub(r"[*_\x60]", "", body).split())):
            comments[review["id"]] = author
        clear = re.fullmatch(r"Resolved blocking review #([0-9]+) at ([0-9a-f]{40})", body)
        if clear and clear[2] == sha == review["commit_id"] and comments.get(int(clear[1])) == author:
            del comments[int(clear[1])]
    return sorted(formal), sorted(comments)


def main():
    env = os.environ
    if env["GITHUB_REPOSITORY"] != REPO or int(env["GITHUB_REPOSITORY_ID"]) != REPO_ID:
        raise ValueError("wrong repository")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    trigger = env["GITHUB_EVENT_NAME"]
    sha = env["GITHUB_SHA"]
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != sha:
        raise ValueError("checkout differs from the event commit")
    is_pr = trigger in {"pull_request", "pull_request_review"}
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
        formal, comments = blocking_reviews(reviews, sha)
        if formal or comments:
            raise ValueError(f"blocking reviewer IDs {formal}, blocking comment review IDs {comments}")
        print(f"Checked {len(reviews)} reviews on PR #{number}.")
    elif sys.argv[1:] == ["validate"] and trigger != "pull_request_review":
        verify_dependencies(json.loads(env["VALIDATE_NEEDS"]))
        run_id, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
        response = read_api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        verify_jobs(response, run_id, attempt, sha, is_pr)
        print(f"{GATE} passed for {sha}. All {len(LEAVES)} jobs succeeded in run {run_id}, attempt {attempt}.")
    else:
        raise ValueError("invalid policy mode")


if __name__ == "__main__":
    main()
