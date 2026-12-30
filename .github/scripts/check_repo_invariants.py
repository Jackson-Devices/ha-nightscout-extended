"""Fast offline repository invariants run in preflight and local checks.

Checks:
  1. Zero suppression comments (# type: ignore, # noqa, # pragma: no cover/branch,
     JS @ts-ignore / @ts-expect-error / eslint-disable / c8 ignore / v8 ignore).
  2. Zero forbidden test skip/xfail/todo/only markers or empty/early-return tests
     across Python and JavaScript test suites (preserving the narrow PARITY_SUBJECT
     legacy / stock.profile guard inside tests_parity/).
  3. strings.json == translations/en.json with no duplicate JSON keys, plus AST
     checks for translation_key / error_reason_translation_key / AGE_SIGNALS /
     CalendarReadError keys.
  4. manifest.json version == CARD_VERSION and a non-empty CHANGELOG.md section.
"""

from __future__ import annotations

import ast
import fnmatch
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tokenize

INTEGRATION_DIR = Path("custom_components/nightscout_extended")
CARD_PATH = INTEGRATION_DIR / "www/nightscout-glucose-card.js"
MANIFEST_PATH = INTEGRATION_DIR / "manifest.json"
STRINGS_PATH = INTEGRATION_DIR / "strings.json"
EN_TRANSLATIONS_PATH = INTEGRATION_DIR / "translations/en.json"

PY_SUPPRESSION_DIRS = (
    "custom_components",
    "tests",
    "tests_ha",
    "tests_parity",
    "tools/quality",
    ".github/scripts",
)
JS_SUPPRESSION_DIRS = ("custom_components", "tests_js", "tests_parity")
TEST_PREFIXES = ("tests/", "tests_ha/", "tests_parity/", "tests_js/")
TEST_EXACT_PATTERNS = (
    "tools/quality/test_*.py",
    ".github/scripts/test_*.py",
)

PY_SUPPRESSION_RE = re.compile(
    r"#\s*(?:type:\s*ignore|noqa|pragma:\s*no\s*(?:cover|branch))\b", re.I
)
JS_SUPPRESSION_RE = re.compile(
    r"(?:@ts-ignore|@ts-expect-error|\beslint-disable|\bc8\s+ignore|\bv8\s+ignore)\b",
    re.I,
)
JS_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
JS_SKIP_METHOD_RE = re.compile(r"\b(?:test|it|describe)\s*\.\s*(?:skip|only|todo)\s*\(")
JS_SKIP_OPTION_RE = re.compile(
    r"\b(?:test|it|describe)\s*\([^,\n]+,\s*\{[^}]*\b(?:skip|todo|only)\s*:", re.S
)
CARD_VERSION_RE = re.compile(r'^export const CARD_VERSION = "([^"]+)";$', re.M)

BAD_SKIP_DECORATORS = {
    "pytest.mark.skip",
    "pytest.mark.skipif",
    "pytest.mark.xfail",
    "mark.skip",
    "mark.skipif",
    "mark.xfail",
    "unittest.skip",
    "unittest.skipIf",
    "unittest.skipUnless",
    "skip",
    "skipif",
    "xfail",
}
PARITY_SKIPIF_DECORATORS = {"pytest.mark.skipif", "mark.skipif", "skipif"}
BAD_SKIP_CALLS = {"pytest.xfail", "xfail", "pytest.importorskip", "importorskip"}
PY_SKIP_CALLS = {"pytest.skip", "skip"}
PYTESTMARK_BAD_NAMES = {"skip", "skipif", "xfail"}


def _is_test_file(rel: str) -> bool:
    if rel.startswith(TEST_PREFIXES):
        return rel.endswith((".py", ".mjs", ".js"))
    return any(fnmatch.fnmatch(rel, pattern) for pattern in TEST_EXACT_PATTERNS)


def _distinct_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _is_parity_guard_expr(node: ast.expr) -> bool:
    """Permit skip in tests_parity/ only when guarded by PARITY_SUBJECT=='legacy' or stock.profile."""
    text = ast.unparse(node)
    return ("PARITY_SUBJECT" in text and "legacy" in text) or "stock.profile" in text


def _strip_js_comments_keep_lines(source: str) -> tuple[str, list[tuple[int, str]]]:
    """Return (code_with_comments_blanked, [(line_no, comment_text), ...])."""
    comments: list[tuple[int, str]] = []
    out: list[str] = []
    i = 0
    n = len(source)
    line = 1
    in_quote: str | None = None
    while i < n:
        ch = source[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(source[i + 1])
                if source[i + 1] == "\n":
                    line += 1
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            if ch == "\n":
                line += 1
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            end = source.find("\n", i + 2)
            if end == -1:
                end = n
            text = source[i:end]
            comments.append((line, text))
            out.append(" " * len(text))
            i = end
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            end = source.find("*/", i + 2)
            if end == -1:
                end = n
            else:
                end += 2
            text = source[i:end]
            comments.append((line, text))
            out.append("".join("\n" if c == "\n" else " " for c in text))
            line += text.count("\n")
            i = end
            continue
        out.append(ch)
        if ch == "\n":
            line += 1
        i += 1
    return "".join(out), comments


def _line_number_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def check_no_suppressions(root: Path) -> list[str]:
    """Reject type/lint/coverage suppression comments in Python and JS/MJS sources."""
    errors: list[str] = []
    seen_py: set[Path] = set()
    for folder in PY_SUPPRESSION_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts or path in seen_py:
                continue
            seen_py.add(path)
            rel = path.relative_to(root).as_posix()
            try:
                source = path.read_text(encoding="utf-8")
                for tok in tokenize.generate_tokens(io.StringIO(source).readline):
                    if tok.type == tokenize.COMMENT and PY_SUPPRESSION_RE.search(tok.string):
                        errors.append(f"{rel}:{tok.start[0]}: forbidden suppression comment: {tok.string.strip()}")
            except (OSError, UnicodeError, tokenize.TokenError) as exc:
                errors.append(f"{rel}: could not scan comments ({exc})")

    seen_js: set[Path] = set()
    for folder in JS_SUPPRESSION_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in {".js", ".mjs"} or path in seen_js or not path.is_file():
                continue
            seen_js.add(path)
            rel = path.relative_to(root).as_posix()
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                errors.append(f"{rel}: could not read file ({exc})")
                continue
            _, comments = _strip_js_comments_keep_lines(source)
            for line_no, text in comments:
                if JS_SUPPRESSION_RE.search(text):
                    snippet = text.strip().splitlines()[0][:80]
                    errors.append(f"{rel}:{line_no}: forbidden JS suppression comment: {snippet}")
    return errors


def _pytestmark_has_skip(value: ast.expr) -> bool:
    for node in ast.walk(value):
        if isinstance(node, ast.Attribute) and node.attr in PYTESTMARK_BAD_NAMES:
            return True
        if isinstance(node, ast.Name) and node.id in PYTESTMARK_BAD_NAMES:
            return True
    return False


def _is_empty_test_body(body: list[ast.stmt]) -> bool:
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        return False
    return True


def _check_test_function(path: str, func: ast.FunctionDef | ast.AsyncFunctionDef, violations: list[str]) -> None:
    if _is_empty_test_body(func.body):
        violations.append(f"{path}:{func.lineno}: empty or no-op test function {func.name}")
    for stmt in func.body:
        if isinstance(stmt, ast.Return):
            violations.append(f"{path}:{stmt.lineno}: top-level return in test function {func.name}")
    for node in ast.walk(func):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Constant) and bool(node.test.value) is False:
            violations.append(f"{path}:{node.lineno}: constant `if False:` branch in test function {func.name}")


def python_skip_violations(path: str, source: str) -> list[str]:
    """Use AST inspection to reject skip/xfail/importorskip/skipTest and empty/early-return tests."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno or 1}: syntax error while scanning tests: {exc.msg}"]
    violations: list[str] = []
    in_parity = path.startswith("tests_parity/")

    def visit(node: ast.AST, guarded: bool, *, in_scope_for_pytestmark: bool = False) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                name = ast.unparse(target)
                if (
                    name in PARITY_SKIPIF_DECORATORS
                    and in_parity
                    and isinstance(dec, ast.Call)
                    and dec.args
                    and _is_parity_guard_expr(dec.args[0])
                ):
                    continue
                if name in BAD_SKIP_DECORATORS:
                    violations.append(f"{path}:{dec.lineno}: forbidden decorator @{name}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                _check_test_function(path, node, violations)
        if isinstance(node, ast.Assign) and in_scope_for_pytestmark:
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "pytestmark" and _pytestmark_has_skip(node.value):
                    violations.append(f"{path}:{node.lineno}: forbidden pytestmark skip/xfail assignment")
        if isinstance(node, ast.AnnAssign) and in_scope_for_pytestmark:
            if (
                isinstance(node.target, ast.Name)
                and node.target.id == "pytestmark"
                and node.value is not None
                and _pytestmark_has_skip(node.value)
            ):
                violations.append(f"{path}:{node.lineno}: forbidden pytestmark skip/xfail assignment")
        if isinstance(node, ast.Call):
            callee = ast.unparse(node.func)
            if callee in BAD_SKIP_CALLS:
                violations.append(f"{path}:{node.lineno}: forbidden {callee}()")
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "skipTest":
                violations.append(f"{path}:{node.lineno}: forbidden {callee}()")
            elif callee in PY_SKIP_CALLS and not (in_parity and guarded):
                violations.append(f"{path}:{node.lineno}: forbidden unguarded {callee}()")
        if isinstance(node, ast.If):
            branch_guarded = guarded or (in_parity and _is_parity_guard_expr(node.test))
            visit(node.test, guarded)
            for child in node.body:
                visit(child, branch_guarded)
            for child in node.orelse:
                visit(child, guarded)
            return
        if isinstance(node, ast.Module):
            for child in node.body:
                visit(child, guarded, in_scope_for_pytestmark=True)
            return
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                visit(child, guarded, in_scope_for_pytestmark=True)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, guarded)

    visit(tree, False)
    return violations


def js_skip_violations(path: str, source: str) -> list[str]:
    """Reject node:test skip/only/todo method forms and option-object forms."""
    code, _ = _strip_js_comments_keep_lines(source)
    violations: list[str] = []
    for match in JS_SKIP_METHOD_RE.finditer(code):
        line_no = _line_number_at(code, match.start())
        violations.append(f"{path}:{line_no}: forbidden JS skip/only/todo call: {match.group(0).strip()}")
    for match in JS_SKIP_OPTION_RE.finditer(code):
        line_no = _line_number_at(code, match.start())
        snippet = " ".join(match.group(0).split())[:80]
        violations.append(f"{path}:{line_no}: forbidden JS skip/only/todo option: {snippet}")
    return violations


def check_test_tree(root: Path) -> list[str]:
    """Scan all repository test files for skips, xfails, todos, empty tests, and early returns."""
    errors: list[str] = []
    scan_dirs = [root / "tests", root / "tests_ha", root / "tests_parity", root / "tests_js",
                 root / "tools/quality", root / ".github/scripts"]
    seen: set[str] = set()
    for base in scan_dirs:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            if rel in seen or not _is_test_file(rel):
                continue
            seen.add(rel)
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                errors.append(f"{rel}: could not read test file ({exc})")
                continue
            if rel.endswith(".py"):
                errors.extend(python_skip_violations(rel, source))
            else:
                errors.extend(js_skip_violations(rel, source))
    return errors


def _dict_diff_keys(left: object, right: object, prefix: str = "") -> list[str]:
    if isinstance(left, dict) and isinstance(right, dict):
        diffs: list[str] = []
        for key in sorted(left.keys() | right.keys()):
            path = f"{prefix}.{key}" if prefix else key
            if key not in left or key not in right:
                diffs.append(path)
            else:
                diffs.extend(_dict_diff_keys(left[key], right[key], path))
        return diffs
    return [prefix or "<root>"] if left != right else []


def check_translations(root: Path) -> list[str]:
    """Verify strings.json == translations/en.json (no duplicate keys) and AST translation_key coverage."""
    errors: list[str] = []
    strings_file = root / STRINGS_PATH
    en_file = root / EN_TRANSLATIONS_PATH
    try:
        strings = json.loads(strings_file.read_text(encoding="utf-8"), object_pairs_hook=_distinct_json_pairs)
    except (OSError, UnicodeError, ValueError) as exc:
        return [f"{STRINGS_PATH.as_posix()}: invalid JSON ({exc})"]
    try:
        en = json.loads(en_file.read_text(encoding="utf-8"), object_pairs_hook=_distinct_json_pairs)
    except (OSError, UnicodeError, ValueError) as exc:
        return [f"{EN_TRANSLATIONS_PATH.as_posix()}: invalid JSON ({exc})"]

    if strings != en:
        diffs = _dict_diff_keys(strings, en)
        errors.append(
            f"strings.json and translations/en.json differ at: {', '.join(diffs[:10])}"
        )

    entity = strings.get("entity") if isinstance(strings.get("entity"), dict) else {}
    sensor_keys = set(entity.get("sensor", {})) if isinstance(entity.get("sensor"), dict) else set()
    calendar_keys = set(entity.get("calendar", {})) if isinstance(entity.get("calendar"), dict) else set()
    issue_keys = set(strings.get("issues", {})) if isinstance(strings.get("issues"), dict) else set()
    exc_keys = set(strings.get("exceptions", {})) if isinstance(strings.get("exceptions"), dict) else set()
    config = strings.get("config") if isinstance(strings.get("config"), dict) else {}
    options = strings.get("options") if isinstance(strings.get("options"), dict) else {}
    config_keys = (
        set(config.get("error", {})) if isinstance(config.get("error"), dict) else set()
    ) | (set(config.get("abort", {})) if isinstance(config.get("abort"), dict) else set())
    options_keys = set(options.get("error", {})) if isinstance(options.get("error"), dict) else set()
    declared = sensor_keys | calendar_keys | issue_keys | exc_keys | config_keys | options_keys

    comp_dir = root / INTEGRATION_DIR
    if not comp_dir.is_dir():
        return errors
    for py_file in sorted(comp_dir.rglob("*.py")):
        rel = py_file.relative_to(root).as_posix()
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, SyntaxError) as exc:
            errors.append(f"{rel}: could not parse ({exc})")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg in {"translation_key", "error_reason_translation_key"}:
                        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            key = kw.value.value
                            if key not in declared:
                                errors.append(f"{rel}:{node.lineno}: undeclared {kw.arg} {key!r}")
                if (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "CalendarReadError"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    reason = node.args[0].value
                    if reason not in exc_keys:
                        errors.append(f"{rel}:{node.lineno}: undeclared CalendarReadError exception key {reason!r}")
        if py_file.name == "age.py":
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "AgeSignal"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    sig_key = node.args[0].value
                    if sig_key not in sensor_keys:
                        errors.append(f"{rel}:{node.lineno}: undeclared AgeSignal sensor key {sig_key!r}")
    return errors


def check_version_and_changelog(root: Path) -> list[str]:
    """Verify manifest.json version == CARD_VERSION and CHANGELOG.md has a non-empty section."""
    errors: list[str] = []
    manifest_file = root / MANIFEST_PATH
    card_file = root / CARD_PATH
    script = root / ".github/scripts/changelog-section.sh"
    try:
        manifest_ver = json.loads(manifest_file.read_text(encoding="utf-8")).get("version")
    except (OSError, UnicodeError, ValueError) as exc:
        return [f"{MANIFEST_PATH.as_posix()}: unreadable manifest ({exc})"]
    if not isinstance(manifest_ver, str) or not manifest_ver.strip():
        return [f"{MANIFEST_PATH.as_posix()}: missing or empty version"]

    try:
        card_text = card_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        errors.append(f"{CARD_PATH.as_posix()}: unreadable card ({exc})")
    else:
        match = CARD_VERSION_RE.search(card_text)
        card_ver = match.group(1) if match else None
        if card_ver != manifest_ver:
            errors.append(
                f"CARD_VERSION ({card_ver!r}) does not match manifest.json version ({manifest_ver!r})"
            )

    if not script.is_file():
        errors.append("missing .github/scripts/changelog-section.sh")
        return errors
    proc = subprocess.run(
        ["bash", str(script), manifest_ver],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        errors.append(f"CHANGELOG.md section check failed for {manifest_ver}: {detail}")
    return errors


def check_all(root: Path) -> list[str]:
    return (
        check_no_suppressions(root)
        + check_test_tree(root)
        + check_translations(root)
        + check_version_and_changelog(root)
    )


def main() -> int:
    errors = check_all(Path.cwd())
    for error in errors:
        print(f"::error::{error}", file=sys.stderr)
    if errors:
        print(f"Repository invariants failed ({len(errors)} issue(s)).", file=sys.stderr)
        return 1
    print("Repository invariants passed (no suppressions, skips, translation drift, or version/changelog mismatch).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
