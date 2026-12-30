"""Pull request policy: Definition of Ready, U-3/U-6/U-7/U-8/U-9/U-14 enforcement.

Run by pr-policy.yml with these environment variables:
    EVENT_NAME   github.event_name (pull_request or pull_request_review)
    PR_BODY      the pull request description
    PR_AUTHOR    the pull request author's login
    PR_DRAFT     "true" for draft PRs, "false" for ready-for-review PRs
    BASE_SHA     the pull request base commit
    HEAD_SHA     the pull request head commit
    GH_TOKEN     optional token for live U-9 Actions run verification

Local usage:
    python3 .github/scripts/check_pr_policy.py --local --pr-body pr.md [--base origin/main] [--draft] [--verify-ci]
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from collections.abc import Callable
import fnmatch
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPO = "Jackson-Devices/ha-nightscout-extended"
REPO_ID = 1466675277


def _load_sibling(module_name: str, filename: str):
    path = Path(__file__).resolve().with_name(filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_exception_register = _load_sibling("check_exception_register", "check_exception_register.py").check
_repo_invariants = _load_sibling("check_repo_invariants", "check_repo_invariants.py")
_python_skip_violations = _repo_invariants.python_skip_violations
_js_skip_violations = _repo_invariants.js_skip_violations

# The headings of .github/pull_request_template.md. Every pull request description must keep all of them.
REQUIRED_HEADINGS = (
    "## Summary",
    "## Parity reference (U-3)",
    "## Nightscout behaviour this PR reproduces (DoR-2)",
    "## Scope (U-7)",
    "## Acceptance criteria",
    "## Universal rules",
    "## Changed test assertions (U-6)",
    "## Exception register (U-8)",
    "## Verification at head",
)
# Template placeholders that mean a section was left unfilled.
PLACEHOLDERS = ("`<sha>`", "`<digest>`", "<link>", "**AC-1** …", "test: `…`")
PRODUCT_PATHS = ("custom_components/",)
CARD_PATH = "custom_components/nightscout_extended/www/nightscout-glucose-card.js"
MANIFEST_PATH = "custom_components/nightscout_extended/manifest.json"
EXCEPTIONS_PATH = "tests_parity/exceptions.json"
REQUIRED_CASES_PATH = "tools/quality/required_cases.py"
STOCK_SH_PATH = "tests_parity/stock.sh"
EXEMPT_AUTHORS = {"dependabot[bot]"}
TEST_PREFIXES = ("tests/", "tests_ha/", "tests_js/", "tests_parity/")
TEST_EXACT_PATTERNS = (
    "tools/quality/test_*.py",
    ".github/scripts/test_*.py",
)
GOVERNANCE_PREFIXES = (".github/",)
GOVERNANCE_EXACT = {
    "CONTRIBUTING.md",
    "SECURITY.md",
    "AGENTS.md",
    "ruff.toml",
    "tools/quality/check_ha_rules.py",
    "tools/quality/test_ha_rules.py",
    "tools/quality/ha_toolchain.py",
    "tools/quality/preflight_local.py",
    "tools/quality/coverage.ini",
    "tools/quality/mypy.ini",
    "tools/quality/requirements-ha-toolchain.txt",
}

PINNED_NIGHTSCOUT_COMMIT = "9cd304f78a5c12401c9711cbd56d2a12eaca0632"
DEFAULT_STOCK_DIGEST = "sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989"
NS_IMAGE_DIGEST_RE = re.compile(r'^NS_IMAGE="[^"]*@(sha256:[0-9a-f]{64})"$', re.M)
DOR2_CITATION_RE = re.compile(
    r"(?:\b(?:lib|static)/[A-Za-z0-9_./-]+|\bcgm-remote-monitor\b|\bN/A\b|\bE-\d+[a-z]\b)"
)
RUN_URL_RE = re.compile(
    rf"https://github\.com/{re.escape(REPO)}/actions/runs/([1-9]\d*)"
)
PENDING_EVIDENCE_RE = re.compile(
    r"\b(?:pending|verified locally|local verified|locally verified|tbd|todo|wip)\b",
    re.I,
)
U9_GUIDANCE = (
    "Keep the PR in Draft while Validate runs — do NOT push dummy commits "
    "(which cancel the 28-minute Validate run). Once Validate succeeds on HEAD_SHA, "
    "update the PR body with its run URL and mark Ready."
)

SUBSTANTIVE_SECTIONS = (
    "## Summary",
    "## Nightscout behaviour this PR reproduces (DoR-2)",
    "## Scope (U-7)",
    "## Acceptance criteria",
    "## Verification at head",
)
FILLER_TOKENS = {"x", "xx", "xxx", "tbd", "todo", "wip", "na", "n/a", "none", "filled in", "placeholder"}
SHA40_RE = re.compile(r"\b[0-9a-f]{40}\b")
SHA256_RE = re.compile(r"\bsha256:[0-9a-f]{64}\b")
AC_LINE_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(?:\*\*)?AC-(\d+)(?:\*\*)?\b(.*)$")
URULE_LINE_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(?:\*\*)?U-(\d+)(?:\*\*)?\b(.*)$")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
SKIP_MARKER_RE = re.compile(
    r"(?:@\s*(?:pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip(?:If|Unless)?)\b"
    r"|\bpytest\.(?:skip|xfail|importorskip)\s*\("
    r"|\b(?:test|it|describe)\s*\.\s*(?:skip|only|todo)\s*\("
    r"|\b(?:test|it|describe)\s*\([^,\n]+,\s*\{[^}]*\b(?:skip|todo|only)\s*:)"
)
ASSERTION_REMOVED_RE = re.compile(
    r"\b(?:assert|assertRaises|expect\s*\(|pytest\.raises\b|(?:async\s+)?def\s+test_|(?:test|it)\s*\()"
)
CARD_VERSION_RE = re.compile(r'^export const CARD_VERSION = "([^"]+)";$', re.M)


def _sections(body: str) -> dict[str, str]:
    """Map each `## ` heading line to the text under it, with HTML comments removed."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).splitlines():
        if line.startswith("## "):
            current = line.strip()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return {heading: "\n".join(lines).strip() for heading, lines in sections.items()}


def _find_section(sections: dict[str, str], prefix: str) -> tuple[str | None, str]:
    heading = next((h for h in sections if h == prefix or h.startswith(prefix + " ")), None)
    return heading, (sections[heading] if heading is not None else "")


def _meaningful_text(text: str) -> str:
    """Strip markdown table dividers and punctuation to measure real prose content."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or re.fullmatch(r"[\|\-\:\s]+", stripped):
            continue
        lines.append(stripped)
    return " ".join(lines).strip()


def _is_filler(text: str) -> bool:
    cleaned = _meaningful_text(text)
    if not cleaned:
        return True
    normalized = re.sub(r"[^a-z0-9/ ]+", "", cleaned.lower()).strip()
    if normalized in FILLER_TOKENS:
        return True
    alnum_count = sum(ch.isalnum() for ch in cleaned)
    return alnum_count < 20


def _is_test_file(path: str) -> bool:
    if path.startswith(TEST_PREFIXES):
        return path.endswith((".py", ".mjs", ".js"))
    return any(fnmatch.fnmatch(path, pattern) for pattern in TEST_EXACT_PATTERNS)


def _is_governance_file(path: str) -> bool:
    return path in GOVERNANCE_EXACT or any(path.startswith(prefix) for prefix in GOVERNANCE_PREFIXES)


def _expected_stock_digest(root: Path | None) -> str:
    if root is not None:
        stock_sh = root / STOCK_SH_PATH
        if stock_sh.is_file():
            match = NS_IMAGE_DIGEST_RE.search(stock_sh.read_text(encoding="utf-8"))
            if match:
                return match.group(1)
    return DEFAULT_STOCK_DIGEST


def discover_test_symbols(root: Path) -> tuple[set[str], set[str], set[str]]:
    """Collect real test file paths, Python test_* function names, and file::test references."""
    files: set[str] = set()
    func_names: set[str] = set()
    qualified: set[str] = set()

    py_globs = [
        *(root / prefix for prefix in ("tests", "tests_ha", "tests_parity")),
        root / "tools/quality",
        root / ".github/scripts",
    ]
    for base in py_globs:
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if not _is_test_file(rel):
                continue
            files.add(rel)
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeError):
                continue
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    func_names.add(node.name)
                    qualified.add(f"{rel}::{node.name}")
                elif isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                            func_names.add(item.name)
                            qualified.add(f"{rel}::{item.name}")
                            qualified.add(f"{rel}::{node.name}::{item.name}")

    js_dir = root / "tests_js"
    if js_dir.is_dir():
        for path in js_dir.rglob("*.mjs"):
            rel = path.relative_to(root).as_posix()
            files.add(rel)
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            for match in re.finditer(r"""\b(?:test|it)\s*\(\s*["']([^"']+)["']""", text):
                func_names.add(match.group(1))
                qualified.add(f"{rel}::{match.group(1)}")

    return files, func_names, qualified


def _extract_test_refs(ac_rest: str) -> list[str]:
    refs = []
    for token in BACKTICK_RE.findall(ac_rest):
        candidate = token.strip()
        base = candidate.split("[", 1)[0]
        if base.startswith("test_") or "::test_" in base or base.endswith((".test.mjs", ".test.js")):
            refs.append(base)
        elif any(base.startswith(prefix) for prefix in TEST_PREFIXES) or base.startswith(
            ("tools/quality/test_", ".github/scripts/test_")
        ):
            if "::" in base:
                refs.append(base)
            elif base.endswith((".py", ".mjs", ".js")) and Path(base).name not in {"conftest.py", "__init__.py"}:
                refs.append(base)
    return refs


def _parse_scope_patterns(section_text: str) -> tuple[list[str], list[str]]:
    patterns: list[str] = []
    errors: list[str] = []
    for raw_line in section_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or not stripped.startswith(("-", "*")):
            continue
        item = stripped[1:].strip()
        if not item:
            continue
        tokens = BACKTICK_RE.findall(item)
        if tokens:
            candidates = [t.strip() for t in tokens if t.strip()]
        else:
            first = item.split()[0].rstrip(":,;")
            candidates = [first] if first else []
        for candidate in candidates:
            cleaned = candidate.lstrip("./") if candidate.startswith("./") else candidate
            if cleaned in {"", "*", "**", "**/*", ".", "./", "*.*"} or (
                any(ch in cleaned for ch in "*?[") and "/" not in cleaned
            ):
                errors.append(f"overly broad scope pattern rejected (U-7): {candidate!r}")
                continue
            patterns.append(cleaned)
    return patterns, errors


def _path_matches_scope(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/"):
            if path.startswith(pattern):
                return True
        elif any(ch in pattern for ch in "*?["):
            if fnmatch.fnmatch(path, pattern):
                return True
        elif path == pattern or path.startswith(pattern + "/"):
            return True
    return False


def _declared_ac_numbers(body: str) -> set[str]:
    sections = _sections(body)
    _, ac_text = _find_section(sections, "## Acceptance criteria")
    return {m.group(2) for line in ac_text.splitlines() if (m := AC_LINE_RE.match(line))}


def template_errors(
    body: str,
    *,
    is_draft: bool = False,
    head_sha: str | None = None,
    root: Path | None = None,
    changed: list[str] | None = None,
) -> list[str]:
    sections = _sections(body)
    errors: list[str] = []
    for required in REQUIRED_HEADINGS:
        heading, content = _find_section(sections, required)
        if heading is None:
            errors.append(f"missing section: {required}")
        elif not content:
            errors.append(f"empty section (write the content, or N/A with a reason): {required}")
        elif required in SUBSTANTIVE_SECTIONS and _is_filler(content):
            errors.append(f"section contains placeholder or trivial filler text: {required}")

    errors += [f"unfilled template placeholder: {text}" for text in PLACEHOLDERS if text in body]

    # Parity reference (U-3): require exact pinned Nightscout commit SHA and stock image digest.
    _, parity_ref = _find_section(sections, "## Parity reference (U-3)")
    if parity_ref:
        stock_changed = bool(changed and STOCK_SH_PATH in changed)
        if not SHA40_RE.search(parity_ref) or not SHA256_RE.search(parity_ref):
            errors.append(
                "## Parity reference (U-3) must record a 40-char Nightscout commit SHA and sha256:<64-hex> image digest"
            )
        elif not stock_changed:
            expected_digest = _expected_stock_digest(root)
            if PINNED_NIGHTSCOUT_COMMIT not in parity_ref or expected_digest not in parity_ref:
                errors.append(
                    f"## Parity reference (U-3) must match pinned Nightscout commit {PINNED_NIGHTSCOUT_COMMIT} "
                    f"and stock image digest {expected_digest}"
                )

    # DoR-2: require Nightscout source citation or explicit HA-boundary / owner exception marker.
    _, dor2_text = _find_section(sections, "## Nightscout behaviour this PR reproduces (DoR-2)")
    if dor2_text and not _is_filler(dor2_text) and not DOR2_CITATION_RE.search(dor2_text):
        errors.append(
            "## Nightscout behaviour this PR reproduces (DoR-2) must cite Nightscout source paths "
            "(lib/... or static/...) or an explicit N/A / E-Nx HA-boundary rationale"
        )

    # Acceptance criteria: sequential AC-1..AC-N with real test references; all ticked + CI URLs when ready.
    _, ac_text = _find_section(sections, "## Acceptance criteria")
    if ac_text:
        ac_matches = [m for line in ac_text.splitlines() if (m := AC_LINE_RE.match(line))]
        if not ac_matches:
            errors.append("## Acceptance criteria must list numbered checkboxes (e.g. - [x] **AC-1** ... `test_...`)")
        else:
            numbers = [int(m.group(2)) for m in ac_matches]
            if numbers != list(range(1, len(numbers) + 1)):
                errors.append(f"## Acceptance criteria numbers must be sequential starting at AC-1 (got {numbers})")
            test_files: set[str] = set()
            test_funcs: set[str] = set()
            test_qual: set[str] = set()
            if root is not None:
                test_files, test_funcs, test_qual = discover_test_symbols(root)
            for m in ac_matches:
                checked, number, rest = m.group(1), m.group(2), m.group(3)
                if not is_draft and checked.lower() != "x":
                    errors.append(f"unticked acceptance criterion on ready PR: AC-{number}")
                refs = _extract_test_refs(rest)
                if not refs:
                    errors.append(f"AC-{number} must name at least one backtick-quoted test symbol or test file")
                elif root is not None:
                    for ref in refs:
                        if ref not in test_files and ref not in test_funcs and ref not in test_qual:
                            errors.append(f"AC-{number} cites nonexistent test reference: `{ref}`")
                if not is_draft:
                    if not RUN_URL_RE.search(rest) or PENDING_EVIDENCE_RE.search(rest):
                        errors.append(
                            f"AC-{number} must cite a completed GitHub Actions run URL (U-9), "
                            f"not local/pending text. {U9_GUIDANCE}"
                        )

    # Universal rules: U-1..U-14 all present; all ticked when ready; U-4 and U-5 carry CI run URLs.
    _, urules_text = _find_section(sections, "## Universal rules")
    if urules_text:
        seen_rules: dict[int, tuple[bool, str]] = {}
        for line in urules_text.splitlines():
            m = URULE_LINE_RE.match(line)
            if m:
                seen_rules[int(m.group(2))] = (m.group(1).lower() == "x", m.group(3))
        missing_rules = [n for n in range(1, 15) if n not in seen_rules]
        if missing_rules:
            errors.append(
                "## Universal rules missing items: " + ", ".join(f"U-{n}" for n in missing_rules)
            )
        if not is_draft:
            unticked = [n for n in range(1, 15) if n in seen_rules and not seen_rules[n][0]]
            if unticked:
                errors.append(
                    "unticked universal rules on ready PR: " + ", ".join(f"U-{n}" for n in unticked)
                )
            for req_rule in (4, 5):
                if req_rule in seen_rules:
                    rest = seen_rules[req_rule][1]
                    if not RUN_URL_RE.search(rest) or PENDING_EVIDENCE_RE.search(rest):
                        errors.append(
                            f"U-{req_rule} must cite a completed GitHub Actions run URL (U-9), "
                            f"not local/pending text. {U9_GUIDANCE}"
                        )

    # Verification at head: on ready PRs, must cite exact HEAD_SHA and a real Actions run URL.
    ver_heading, ver_text = _find_section(sections, "## Verification at head")
    if not is_draft and ver_heading is not None:
        combined_ver = f"{ver_heading}\n{ver_text}"
        if head_sha and head_sha not in combined_ver:
            errors.append(f"## Verification at head must cite current head SHA {head_sha}")
        if not RUN_URL_RE.search(ver_text) or PENDING_EVIDENCE_RE.search(ver_text):
            errors.append(
                "## Verification at head must cite a completed GitHub Actions run URL (U-9), "
                f"not local/pending text. {U9_GUIDANCE}"
            )

    return errors


def ci_evidence_errors(
    body: str,
    head_sha: str,
    fetch_run: Callable[[str], dict],
) -> list[str]:
    """Verify every Actions run URL cited on a ready PR completed successfully on head_sha."""
    sections = _sections(body)
    _, ac_text = _find_section(sections, "## Acceptance criteria")
    _, urules_text = _find_section(sections, "## Universal rules")
    _, ver_text = _find_section(sections, "## Verification at head")

    cited_ids: set[str] = set()
    for line in ac_text.splitlines():
        if AC_LINE_RE.match(line):
            cited_ids.update(RUN_URL_RE.findall(line))
    for line in urules_text.splitlines():
        m = URULE_LINE_RE.match(line)
        if m and int(m.group(2)) in (4, 5):
            cited_ids.update(RUN_URL_RE.findall(m.group(3)))
    ver_ids = set(RUN_URL_RE.findall(ver_text))
    cited_ids.update(ver_ids)

    if not cited_ids:
        return [f"No GitHub Actions run URLs cited for U-9 verification at {head_sha}. {U9_GUIDANCE}"]

    errors: list[str] = []
    cache: dict[str, dict] = {}
    for run_id in sorted(cited_ids, key=int):
        try:
            run = fetch_run(run_id)
        except Exception as exc:  # Report any GitHub API or subprocess failure as a U-9 error.
            errors.append(f"U-9 could not verify Actions run {run_id}: {exc}")
            continue
        cache[run_id] = run
        if (run.get("repository") or {}).get("id") != REPO_ID:
            errors.append(f"U-9 Actions run {run_id} belongs to a different repository")
        if run.get("head_sha") != head_sha:
            errors.append(
                f"U-9 Actions run {run_id} is for commit {run.get('head_sha')}, expected {head_sha}. {U9_GUIDANCE}"
            )
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            errors.append(
                f"U-9 Actions run {run_id} did not complete successfully "
                f"(status={run.get('status')!r}, conclusion={run.get('conclusion')!r})"
            )

    validate_verified = any(
        run_id in cache
        and (cache[run_id].get("path") or "").split("@", 1)[0] == ".github/workflows/validate.yml"
        and cache[run_id].get("head_sha") == head_sha
        and cache[run_id].get("status") == "completed"
        and cache[run_id].get("conclusion") == "success"
        for run_id in ver_ids
    )
    if not validate_verified:
        errors.append(
            f"## Verification at head must link a completed green Validate run for {head_sha} (U-9). {U9_GUIDANCE}"
        )
    return errors


def scope_errors(body: str, changed: list[str]) -> list[str]:
    sections = _sections(body)
    _, scope_text = _find_section(sections, "## Scope (U-7)")
    patterns, errors = _parse_scope_patterns(scope_text)
    if not patterns:
        errors.append("## Scope (U-7) must list at least one concrete repository path or directory")
        return errors
    out_of_scope = [path for path in changed if not _path_matches_scope(path, patterns)]
    if out_of_scope:
        errors.append(f"changed files outside declared ## Scope (U-7): {', '.join(out_of_scope[:10])}")
    product_changed = [path for path in changed if path.startswith(PRODUCT_PATHS)]
    governance_changed = [path for path in changed if _is_governance_file(path)]
    if product_changed and governance_changed:
        errors.append(
            "U-7 separation of duties: feature PRs modifying custom_components/ cannot also modify "
            f"governance/CI gate files ({', '.join(governance_changed[:8])})"
        )
    return errors


def changelog_errors(
    changed: list[str],
    *,
    changelog_added_lines: list[str] | None = None,
    root: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    product = [path for path in changed if path.startswith(PRODUCT_PATHS)]
    if product:
        if "CHANGELOG.md" not in changed:
            errors.append(f"product files changed without a CHANGELOG.md entry (U-14): {', '.join(product[:5])}")
        elif changelog_added_lines is not None:
            meaningful = [line for line in changelog_added_lines if line.strip()]
            if not meaningful:
                errors.append("CHANGELOG.md was modified without adding a non-blank changelog entry (U-14)")
    if root is not None and (CARD_PATH in changed or MANIFEST_PATH in changed):
        manifest_file = root / MANIFEST_PATH
        card_file = root / CARD_PATH
        if manifest_file.is_file() and card_file.is_file():
            manifest_ver = json.loads(manifest_file.read_text(encoding="utf-8")).get("version")
            card_match = CARD_VERSION_RE.search(card_file.read_text(encoding="utf-8"))
            card_ver = card_match.group(1) if card_match else None
            if not manifest_ver or card_ver != manifest_ver:
                errors.append(
                    f"CARD_VERSION ({card_ver!r}) does not match manifest.json version ({manifest_ver!r}) (U-14)"
                )
    return errors


def _extract_assertion_multiset(source: str) -> tuple[set[str], dict[str, Counter[str]]] | None:
    """Return (top_level_test_and_class_names, {qual_func_name: Counter(assertion_dumps)}) or None on syntax error."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    symbols: set[str] = set()
    assertions: dict[str, Counter[str]] = {}

    def record_func(qual: str, func: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        counter: Counter[str] = Counter()
        for node in ast.walk(func):
            if isinstance(node, ast.Assert):
                counter[ast.dump(node, include_attributes=False)] += 1
            elif isinstance(node, ast.Call):
                callee = ast.unparse(node.func)
                if callee == "pytest.raises" or callee.endswith(".assertRaises") or (
                    isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert")
                ):
                    counter[ast.dump(node, include_attributes=False)] += 1
        assertions[qual] = counter

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                symbols.add(node.name)
            record_func(node.name, node)
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("Test"):
                symbols.add(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{node.name}.{item.name}"
                    if item.name.startswith("test_"):
                        symbols.add(qual)
                    record_func(qual, item)
    return symbols, assertions


def _python_test_ast_weakened(old_src: str, new_src: str) -> bool:
    """Return True if any test/class was removed/renamed or any function lost an assertion/raises."""
    old_info = _extract_assertion_multiset(old_src)
    new_info = _extract_assertion_multiset(new_src)
    if old_info is None or new_info is None:
        return True
    old_symbols, old_assertions = old_info
    new_symbols, new_assertions = new_info
    if old_symbols - new_symbols:
        return True
    for func_name, old_counts in old_assertions.items():
        if func_name not in new_assertions:
            if sum(old_counts.values()) > 0:
                return True
            continue
        if old_counts - new_assertions[func_name]:
            return True
    return False


def _git_show(ref: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


def _load_suites_from_source(source: str, label: str) -> dict[str, set[tuple[str, str]]]:
    namespace: dict[str, object] = {}
    exec(compile(source, label, "exec"), namespace)
    raw = namespace.get("SUITES")
    if not isinstance(raw, dict):
        raise ValueError(f"{label}: missing SUITES mapping")
    return {str(k): set(v) for k, v in raw.items()}


def _required_cases_removed(old_src: str, new_src: str) -> bool:
    try:
        old_suites = _load_suites_from_source(old_src, "base:required_cases.py")
        new_suites = _load_suites_from_source(new_src, "head:required_cases.py")
    except (SyntaxError, ValueError, TypeError):
        return True
    for suite, required in old_suites.items():
        if required - new_suites.get(suite, set()):
            return True
    return False


def test_diff_errors(
    body: str,
    diff_text: str,
    *,
    changed: list[str] | None = None,
    root: Path | None = None,
    base_sha: str | None = None,
) -> list[str]:
    """U-6 anti-weakening guard: reject skip/xfail/todo markers, deleted test files,
    removed required cases, and unjustified removed assertions."""
    errors: list[str] = []
    old_file: str | None = None
    new_file: str | None = None
    current_file: str | None = None
    weakened_files: set[str] = set()
    added_skips: list[str] = []

    compare_base = merge_base(base_sha) if (root is not None and base_sha is not None) else None
    ast_checked_py: set[str] = set()

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            old_file = None
            new_file = None
            current_file = None
            continue
        if line.startswith("--- "):
            raw = line[4:].strip()
            old_file = None if raw == "/dev/null" else raw.removeprefix("a/")
            continue
        if line.startswith("+++ "):
            raw = line[4:].strip()
            new_file = None if raw == "/dev/null" else raw.removeprefix("b/")
            current_file = new_file or old_file
            if new_file is None and old_file and _is_test_file(old_file):
                weakened_files.add(old_file)
            continue
        if line.startswith("@@ "):
            continue
        if not current_file or not _is_test_file(current_file):
            continue
        if line.startswith("+"):
            added = line[1:]
            if current_file.endswith((".mjs", ".js")) and SKIP_MARKER_RE.search(added):
                added_skips.append(f"{current_file}: {added.strip()[:80]}")
            elif root is None and current_file.endswith(".py") and SKIP_MARKER_RE.search(added):
                if current_file.startswith("tests_parity/") and "legacy" in added.lower():
                    continue
                added_skips.append(f"{current_file}: {added.strip()[:80]}")
        elif line.startswith("-"):
            if current_file.endswith(".py") and compare_base is not None and root is not None:
                if current_file not in ast_checked_py:
                    ast_checked_py.add(current_file)
                    old_src = _git_show(compare_base, current_file)
                    target = root / current_file
                    if old_src is not None:
                        if not target.is_file() or _python_test_ast_weakened(
                            old_src, target.read_text(encoding="utf-8")
                        ):
                            weakened_files.add(current_file)
                    elif ASSERTION_REMOVED_RE.search(line[1:]):
                        weakened_files.add(current_file)
            elif ASSERTION_REMOVED_RE.search(line[1:]):
                weakened_files.add(current_file)

    if root is not None and changed is not None:
        for rel in changed:
            if not _is_test_file(rel):
                continue
            target = root / rel
            if not target.is_file():
                continue
            content = target.read_text(encoding="utf-8")
            if rel.endswith(".py"):
                added_skips.extend(_python_skip_violations(rel, content))
            elif rel.endswith((".mjs", ".js")):
                added_skips.extend(_js_skip_violations(rel, content))

        if REQUIRED_CASES_PATH in changed and compare_base is not None:
            old_rc = _git_show(compare_base, REQUIRED_CASES_PATH)
            new_rc_path = root / REQUIRED_CASES_PATH
            if old_rc is not None:
                if not new_rc_path.is_file() or _required_cases_removed(
                    old_rc, new_rc_path.read_text(encoding="utf-8")
                ):
                    weakened_files.add(REQUIRED_CASES_PATH)

    for skip in added_skips[:10]:
        errors.append(f"test skip/xfail/only/todo or empty-test marker rejected (U-6): {skip}")

    if weakened_files:
        sections = _sections(body)
        _, u6_text = _find_section(sections, "## Changed test assertions (U-6)")
        if not u6_text or _is_filler(u6_text):
            errors.append(
                "removed test assertions, files, required cases, or test functions require explicit "
                f"justification in ## Changed test assertions (U-6): {', '.join(sorted(weakened_files))}"
            )
        else:
            missing_files = [f for f in sorted(weakened_files) if f not in u6_text]
            if missing_files:
                errors.append(
                    "## Changed test assertions (U-6) must name every test file with removed assertions: "
                    + ", ".join(missing_files)
                )
            cited_acs = re.findall(r"\bAC-(\d+)\b", u6_text)
            if not cited_acs:
                errors.append(
                    "## Changed test assertions (U-6) must cite the AC-N requiring each changed assertion"
                )
            else:
                declared_acs = _declared_ac_numbers(body)
                unknown_acs = sorted({f"AC-{n}" for n in cited_acs if n not in declared_acs})
                if unknown_acs:
                    errors.append(
                        "## Changed test assertions (U-6) cites AC numbers not present in "
                        f"## Acceptance criteria: {', '.join(unknown_acs)}"
                    )
    return errors


def exception_register_errors(body: str, changed: list[str], *, root: Path | None = None) -> list[str]:
    if EXCEPTIONS_PATH not in changed:
        return []
    errors: list[str] = []
    sections = _sections(body)
    _, u8_text = _find_section(sections, "## Exception register (U-8)")
    if not u8_text or _is_filler(u8_text) or "no new exception" in u8_text.lower():
        errors.append(
            "tests_parity/exceptions.json changed: document the owner-approved entry in ## Exception register (U-8)"
        )
    if root is not None and (root / EXCEPTIONS_PATH).is_file():
        data = json.loads((root / EXCEPTIONS_PATH).read_text(encoding="utf-8"))
        errors.extend(check_exception_register(data, REPO))
    return errors


def merge_base(base: str) -> str:
    result = subprocess.run(
        ["git", "merge-base", base, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return base


def changed_files(base: str) -> list[str]:
    ref = merge_base(base)
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", ref, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not diff against the base commit: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line]


def added_lines(base: str, path: str) -> list[str]:
    ref = merge_base(base)
    result = subprocess.run(
        ["git", "diff", "--unified=0", ref, "HEAD", "--", path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not diff {path}: {result.stderr.strip()}")
    return [line[1:] for line in result.stdout.splitlines() if line.startswith("+") and not line.startswith("+++ ")]


def test_files_diff(base: str, changed: list[str]) -> str:
    targets = [path for path in changed if _is_test_file(path)]
    if not targets:
        return ""
    ref = merge_base(base)
    result = subprocess.run(
        ["git", "diff", "--no-renames", "--unified=0", ref, "HEAD", "--", *targets],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not diff test files: {result.stderr.strip()}")
    return result.stdout


def _fetch_actions_run(run_id: str) -> dict:
    raw = subprocess.check_output(
        [
            "gh", "api", "--hostname", "github.com", "--method", "GET",
            "--header", "Accept: application/vnd.github+json",
            "--header", "X-GitHub-Api-Version: 2022-11-28",
            f"/repos/{REPO}/actions/runs/{run_id}",
        ],
        timeout=30,
    )
    return json.loads(raw)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="validate local branch and PR body file")
    parser.add_argument("--base", default="origin/main", help="base ref for --local (default: origin/main)")
    parser.add_argument("--pr-body", type=Path, help="markdown file containing the PR description for --local")
    parser.add_argument("--draft", action="store_true", help="treat --local PR body as a draft PR")
    parser.add_argument("--verify-ci", action="store_true", help="verify cited Actions run URLs via gh api")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.local:
        if args.pr_body is None:
            print("::error::--local requires --pr-body <file>", file=sys.stderr)
            return 1
        body = re.sub(r"\r\n?", "\n", args.pr_body.read_text(encoding="utf-8"))
        is_draft = args.draft
        base_sha = args.base
        head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        verify_ci = args.verify_ci and not is_draft
    else:
        if os.environ.get("EVENT_NAME") not in {"pull_request", "pull_request_review"}:
            print("Not a pull request: no description or changelog to check.")
            return 0
        if os.environ.get("PR_AUTHOR") in EXEMPT_AUTHORS:
            print("Dependabot pull request: exempt from the template and changelog checks.")
            return 0
        body = re.sub(r"\r\n?", "\n", os.environ.get("PR_BODY") or "")
        is_draft = os.environ.get("PR_DRAFT", "false").lower() == "true"
        base_sha = os.environ["BASE_SHA"]
        head_sha = os.environ.get("HEAD_SHA") or None
        verify_ci = not is_draft and bool(head_sha) and bool(os.environ.get("GH_TOKEN"))

    root = Path.cwd()
    changed = changed_files(base_sha)
    cl_added = added_lines(base_sha, "CHANGELOG.md") if "CHANGELOG.md" in changed else None
    t_diff = test_files_diff(base_sha, changed)

    errors = (
        template_errors(body, is_draft=is_draft, head_sha=head_sha, root=root, changed=changed)
        + scope_errors(body, changed)
        + changelog_errors(changed, changelog_added_lines=cl_added, root=root)
        + test_diff_errors(body, t_diff, changed=changed, root=root, base_sha=base_sha)
        + exception_register_errors(body, changed, root=root)
    )
    if verify_ci and head_sha:
        errors += ci_evidence_errors(body, head_sha, _fetch_actions_run)

    for error in errors:
        print(f"::error::{error}")
    if errors:
        print("Fill in the pull request description from .github/pull_request_template.md (CONTRIBUTING.md, DoR).")
        return 1
    print(f"Pull request policy passed ({len(changed)} changed files verified against scope, U-6, U-8, and U-14).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
