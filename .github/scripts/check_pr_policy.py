"""Pull request policy: Definition of Ready, U-6 anti-weakening test diff guard, U-7 scope,
U-8 exception register, and U-14 changelog & version alignment.

Run by pr-policy.yml with these environment variables:
    EVENT_NAME   github.event_name (pull_request or pull_request_review)
    PR_BODY      the pull request description
    PR_AUTHOR    the pull request author's login
    PR_DRAFT     "true" for draft PRs, "false" for ready-for-review PRs
    BASE_SHA     the pull request base commit
    HEAD_SHA     the pull request head commit
"""

from __future__ import annotations

import ast
import fnmatch
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def _load_exception_checker():
    path = Path(__file__).resolve().with_name("check_exception_register.py")
    spec = importlib.util.spec_from_file_location("check_exception_register", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check


check_exception_register = _load_exception_checker()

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
EXEMPT_AUTHORS = {"dependabot[bot]"}
TEST_PREFIXES = ("tests/", "tests_ha/", "tests_js/", "tests_parity/")
TEST_EXACT_PATTERNS = (
    "tools/quality/test_*.py",
    ".github/scripts/test_*.py",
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
URULE_LINE_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(?:\*\*)?U-(\d+)(?:\*\*)?\b")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
SKIP_MARKER_RE = re.compile(
    r"(?:@\s*(?:pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip(?:If|Unless)?)\b"
    r"|\bpytest\.(?:skip|xfail)\s*\("
    r"|\b(?:test|it|describe)\.(?:skip|only)\s*\()"
)
ASSERTION_REMOVED_RE = re.compile(r"\b(?:assert|expect\s*\(|(?:async\s+)?def\s+test_)")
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
        if (
            base.startswith("test_")
            or "::test_" in base
            or base.endswith(".test.mjs")
            or any(base.startswith(prefix) for prefix in TEST_PREFIXES)
            or base.startswith(("tools/quality/test_", ".github/scripts/test_"))
        ):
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


def template_errors(
    body: str,
    *,
    is_draft: bool = False,
    head_sha: str | None = None,
    root: Path | None = None,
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

    # Parity reference (U-3): require pinned 40-hex commit SHA and sha256 digest unless explicitly N/A with reason.
    _, parity_ref = _find_section(sections, "## Parity reference (U-3)")
    if parity_ref:
        if not SHA40_RE.search(parity_ref) or not SHA256_RE.search(parity_ref):
            errors.append(
                "## Parity reference (U-3) must record a 40-char Nightscout commit SHA and sha256:<64-hex> image digest"
            )

    # Acceptance criteria: sequential AC-1..AC-N with real test references; all ticked when ready.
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
                        if (
                            ref not in test_files
                            and ref not in test_funcs
                            and ref not in test_qual
                        ):
                            errors.append(f"AC-{number} cites nonexistent test reference: `{ref}`")

    # Universal rules: U-1..U-14 all present; all ticked when ready.
    _, urules_text = _find_section(sections, "## Universal rules")
    if urules_text:
        seen_rules: dict[int, bool] = {}
        for line in urules_text.splitlines():
            m = URULE_LINE_RE.match(line)
            if m:
                seen_rules[int(m.group(2))] = m.group(1).lower() == "x"
        missing_rules = [n for n in range(1, 15) if n not in seen_rules]
        if missing_rules:
            errors.append(
                "## Universal rules missing items: " + ", ".join(f"U-{n}" for n in missing_rules)
            )
        if not is_draft:
            unticked = [n for n in range(1, 15) if seen_rules.get(n) is False]
            if unticked:
                errors.append(
                    "unticked universal rules on ready PR: " + ", ".join(f"U-{n}" for n in unticked)
                )

    # Verification at head: on ready PRs, must cite exact HEAD_SHA.
    ver_heading, ver_text = _find_section(sections, "## Verification at head")
    if head_sha and not is_draft and ver_heading is not None:
        combined_ver = f"{ver_heading}\n{ver_text}"
        if head_sha not in combined_ver:
            errors.append(f"## Verification at head must cite current head SHA {head_sha}")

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


def _is_parity_guard_test(node: ast.expr) -> bool:
    """Permit runtime pytest.skip in tests_parity/ only when guarded by PARITY_SUBJECT=='legacy' or stock.profile."""
    text = ast.unparse(node)
    return ("PARITY_SUBJECT" in text and "legacy" in text) or "stock.profile" in text


def _python_skip_violations(path: str, source: str) -> list[str]:
    """Use AST inspection to find forbidden skip/xfail decorators or unguarded pytest.skip calls."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    violations: list[str] = []
    in_parity = path.startswith("tests_parity/")
    bad_decorators = {
        "pytest.mark.skip",
        "pytest.mark.skipif",
        "pytest.mark.xfail",
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
    }

    def visit(node: ast.AST, guarded: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                name = ast.unparse(target)
                if name == "pytest.mark.skipif" and in_parity and isinstance(dec, ast.Call) and dec.args:
                    if _is_parity_guard_test(dec.args[0]):
                        continue
                if name in bad_decorators:
                    violations.append(f"{path}:{dec.lineno}: forbidden decorator @{name}")
        if isinstance(node, ast.Call):
            callee = ast.unparse(node.func)
            if callee == "pytest.xfail":
                violations.append(f"{path}:{node.lineno}: forbidden pytest.xfail()")
            elif callee == "pytest.skip":
                if not (in_parity and guarded):
                    violations.append(f"{path}:{node.lineno}: forbidden unguarded pytest.skip()")
        if isinstance(node, ast.If):
            branch_guarded = guarded or (in_parity and _is_parity_guard_test(node.test))
            visit(node.test, guarded)
            for child in node.body:
                visit(child, branch_guarded)
            for child in node.orelse:
                visit(child, guarded)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, guarded)

    visit(tree, False)
    return violations


def test_diff_errors(
    body: str,
    diff_text: str,
    *,
    changed: list[str] | None = None,
    root: Path | None = None,
) -> list[str]:
    """U-6 anti-weakening guard: reject skip/xfail markers via AST and require justification for removed assertions."""
    errors: list[str] = []
    current_file: str | None = None
    weakened_files: set[str] = set()
    added_skips: list[str] = []

    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            continue
        if line.startswith("--- ") or line.startswith("@@ "):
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
            removed = line[1:]
            if ASSERTION_REMOVED_RE.search(removed):
                weakened_files.add(current_file)

    if root is not None and changed is not None:
        for rel in changed:
            if not _is_test_file(rel) or not rel.endswith(".py"):
                continue
            target = root / rel
            if target.is_file():
                added_skips.extend(_python_skip_violations(rel, target.read_text(encoding="utf-8")))

    for skip in added_skips[:10]:
        errors.append(f"test skip/xfail/only marker rejected (U-6): {skip}")

    if weakened_files:
        sections = _sections(body)
        _, u6_text = _find_section(sections, "## Changed test assertions (U-6)")
        if not u6_text or _is_filler(u6_text):
            errors.append(
                "removed test assertions or test functions require explicit justification in "
                f"## Changed test assertions (U-6): {', '.join(sorted(weakened_files))}"
            )
        else:
            missing_files = [f for f in sorted(weakened_files) if f not in u6_text]
            if missing_files:
                errors.append(
                    "## Changed test assertions (U-6) must name every test file with removed assertions: "
                    + ", ".join(missing_files)
                )
            if not re.search(r"\bAC-\d+\b", u6_text):
                errors.append(
                    "## Changed test assertions (U-6) must cite the AC-N requiring each changed assertion"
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
        errors.extend(check_exception_register(data, "Jackson-Devices/ha-nightscout-extended"))
    return errors


def changed_files(base: str) -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", base, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not diff against the base commit: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line]


def added_lines(base: str, path: str) -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--unified=0", base, "HEAD", "--", path],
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
    result = subprocess.run(
        ["git", "diff", "--no-renames", "--unified=0", base, "HEAD", "--", *targets],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not diff test files: {result.stderr.strip()}")
    return result.stdout


def main() -> int:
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
    root = Path.cwd()

    changed = changed_files(base_sha)
    cl_added = added_lines(base_sha, "CHANGELOG.md") if "CHANGELOG.md" in changed else None
    t_diff = test_files_diff(base_sha, changed)

    errors = (
        template_errors(body, is_draft=is_draft, head_sha=head_sha, root=root)
        + scope_errors(body, changed)
        + changelog_errors(changed, changelog_added_lines=cl_added, root=root)
        + test_diff_errors(body, t_diff, changed=changed, root=root)
        + exception_register_errors(body, changed, root=root)
    )
    for error in errors:
        print(f"::error::{error}")
    if errors:
        print("Fill in the pull request description from .github/pull_request_template.md (CONTRIBUTING.md, DoR).")
        return 1
    print(f"Pull request policy passed ({len(changed)} changed files verified against scope, U-6, U-8, and U-14).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
