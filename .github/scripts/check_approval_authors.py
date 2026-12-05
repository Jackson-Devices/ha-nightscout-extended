"""Every owner approval must be a comment the owner typed, not one posted by an app (CONTRIBUTING.md, U-8).

The owner, Codex and Claude share one GitHub account, so the comment author can't tell them apart. GitHub does
record the app a comment was posted through (`performed_via_github_app`): Codex posts as
`chatgpt-codex-connector`, Claude Code as `claude`. A comment typed by a person on github.com or in the GitHub
mobile app has none. This check fails for any approval that is missing, not on this repository's own pull
requests or issues, posted through any app, or empty.

Approvals checked:
    tests_parity/exceptions.json            every entry's "approval"
    docs/quality/ha-rules.json (if present) every rule's "review"."url"

Run by the pr-policy job with GH_TOKEN and GITHUB_REPOSITORY set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
from typing import Callable
import urllib.error
import urllib.request

API = "https://api.github.com"


def approval_links(root: Path) -> list[tuple[str, str]]:
    """(where, url) for every recorded approval."""
    links: list[tuple[str, str]] = []
    register = root / "tests_parity" / "exceptions.json"
    if register.exists():
        data = json.loads(register.read_text(encoding="utf-8"))
        for section, entries in data.items():
            if isinstance(entries, dict):
                for exception_id, entry in entries.items():
                    if isinstance(entry, dict) and "approval" in entry:
                        links.append((f"exceptions.json {section}.{exception_id}", entry["approval"]))
    rules = root / "docs" / "quality" / "ha-rules.json"
    if rules.exists():
        for rule in json.loads(rules.read_text(encoding="utf-8")).get("rules", []):
            review = rule.get("review") if isinstance(rule, dict) else None
            if isinstance(review, dict) and "url" in review:
                links.append((f"ha-rules.json {rule.get('id')}", review["url"]))
    return links


def check(links: list[tuple[str, str]], repository: str, fetch: Callable[[str], dict | None]) -> list[str]:
    pattern = re.compile(
        rf"https://github\.com/{re.escape(repository)}/(?:pull|issues)/(\d+)#issuecomment-(\d+)", re.IGNORECASE
    )
    errors = []
    for where, url in links:
        match = pattern.fullmatch(url) if isinstance(url, str) else None
        if not match:
            errors.append(f"{where}: approval is not a comment on a {repository} pull request or issue: {url}")
            continue
        number, comment_id = match.groups()
        comment = fetch(f"/repos/{repository}/issues/comments/{comment_id}")
        if comment is None:
            errors.append(f"{where}: approval comment {comment_id} does not exist")
            continue
        if not str(comment.get("issue_url", "")).endswith(f"/repos/{repository}/issues/{number}"):
            errors.append(f"{where}: comment {comment_id} is not on #{number}")
        app = comment.get("performed_via_github_app")
        if app:
            slug = app.get("slug") if isinstance(app, dict) else app
            errors.append(f"{where}: comment {comment_id} was posted through the app '{slug}', not typed by "
                          "the owner. An agent cannot approve its own work: the owner must type the approval.")
        if not str(comment.get("body") or "").strip():
            errors.append(f"{where}: comment {comment_id} is empty")
    return errors


def github_fetch(token: str) -> Callable[[str], dict | None]:
    def fetch(path: str) -> dict | None:
        request = urllib.request.Request(API + path, headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "approval-author-check",
        })
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"GitHub API {path}: HTTP {exc.code}") from None
    return fetch


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GH_TOKEN")
    if not repository or not token:
        print("::error::GITHUB_REPOSITORY and GH_TOKEN are required to check approval authors")
        return 1
    links = approval_links(Path("."))
    errors = check(links, repository, github_fetch(token))
    for error in errors:
        print(f"::error::{error}")
    if errors:
        return 1
    print(f"All {len(links)} recorded approval(s) were typed by a person, not posted through an app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
