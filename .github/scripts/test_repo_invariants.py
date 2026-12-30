"""Negative controls for .github/scripts/check_repo_invariants.py."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from check_repo_invariants import (
    check_all,
    check_no_suppressions,
    check_test_tree,
    check_translations,
    check_version_and_changelog,
    js_skip_violations,
    python_skip_violations,
)


class RepoInvariantTests(unittest.TestCase):
    def _make_root(self) -> Path:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        return Path(scratch.name)

    def test_live_repository_passes_all_invariants(self):
        self.assertEqual(check_all(Path.cwd()), [])

    def test_python_suppression_comments_rejected_and_strings_ignored(self):
        root = self._make_root()
        target = root / "custom_components/mod.py"
        target.parent.mkdir(parents=True)
        target.write_text('S = "# type: ignore"\nN = "# noqa"\nP = "# pragma: no cover"\n', encoding="utf-8")
        self.assertEqual(check_no_suppressions(root), [])

        for marker in ("# type: ignore", "# type: ignore[misc]", "# noqa: F401", "# pragma: no cover",
                       "# pragma: no branch"):
            target.write_text(f"x = 1  {marker}\n", encoding="utf-8")
            with self.subTest(marker=marker):
                self.assertTrue(check_no_suppressions(root))

    def test_js_suppression_comments_rejected_and_strings_ignored(self):
        root = self._make_root()
        target = root / "tests_js/sample.test.mjs"
        target.parent.mkdir(parents=True)
        target.write_text('const s = "// @ts-ignore";\n', encoding="utf-8")
        self.assertEqual(check_no_suppressions(root), [])

        for marker in ("// @ts-ignore", "// @ts-expect-error", "/* eslint-disable no-unused-vars */",
                       "/* c8 ignore next */", "/* v8 ignore start */"):
            target.write_text(f"{marker}\nconst a = 1;\n", encoding="utf-8")
            with self.subTest(marker=marker):
                self.assertTrue(check_no_suppressions(root))

    def test_python_skip_and_noop_detectors(self):
        bad_cases = (
            ("pytestmark-skip", "import pytest\npytestmark = pytest.mark.skip(reason='no')\n"),
            ("pytestmark-list", "import pytest\npytestmark = [pytest.mark.xfail]\n"),
            ("pytestmark-ann", "import pytest\npytestmark: object = pytest.mark.skipif(True, reason='x')\n"),
            ("importorskip", "import pytest\npytest.importorskip('foo')\n"),
            ("self-skiptest", "def test_a(self):\n    self.skipTest('nope')\n"),
            ("aliased-skip", "from pytest import skip\ndef test_a():\n    skip('nope')\n"),
            ("aliased-xfail", "from pytest import xfail\ndef test_a():\n    xfail('nope')\n"),
            ("empty-pass", "def test_a():\n    pass\n"),
            ("empty-docstring", 'def test_a():\n    """Docstring only."""\n'),
            ("empty-ellipsis", "def test_a():\n    ...\n"),
            ("top-level-return", "def test_a():\n    return\n    assert True\n"),
            ("if-false", "def test_a():\n    if False:\n        assert 1 == 2\n    assert True\n"),
        )
        for label, source in bad_cases:
            with self.subTest(label=label):
                self.assertTrue(python_skip_violations("tests/test_sample.py", source), label)

        # Single-expression call body (like self.assertEqual(...)) must NOT be flagged as empty.
        valid = "class T:\n    def test_ok(self):\n        self.assertEqual(1, 1)\n"
        self.assertEqual(python_skip_violations("tests/test_sample.py", valid), [])

        # Narrow parity guard remains allowed in tests_parity/ only.
        parity_guard = (
            "def test_p():\n    if os.environ.get('PARITY_SUBJECT') == 'legacy':\n        pytest.skip('old')\n"
        )
        self.assertEqual(python_skip_violations("tests_parity/test_p.py", parity_guard), [])
        self.assertTrue(python_skip_violations("tests/test_p.py", parity_guard))

    def test_js_skip_todo_only_detectors(self):
        bad_cases = (
            'test.skip("a", () => {});',
            'test.todo("a");',
            'test.only("a", () => {});',
            'it.skip("a", () => {});',
            'describe.only("a", () => {});',
            'test("a", { skip: true }, () => {});',
            'test("a", { todo: true }, () => {});',
            'test("a", { only: true }, () => {});',
        )
        for source in bad_cases:
            with self.subTest(source=source):
                self.assertTrue(js_skip_violations("tests_js/a.test.mjs", source))

        commented = '// test.skip("a", () => {});\n/* test("b", { todo: true }, () => {}); */\ntest("ok", () => {});\n'
        self.assertEqual(js_skip_violations("tests_js/a.test.mjs", commented), [])

    def test_check_test_tree_catches_js_and_py_violations(self):
        root = self._make_root()
        js = root / "tests_js/bad.test.mjs"
        js.parent.mkdir(parents=True)
        js.write_text('test("x", { todo: true }, () => {});\n', encoding="utf-8")
        py = root / "tests/test_bad.py"
        py.parent.mkdir(parents=True)
        py.write_text("def test_empty():\n    pass\n", encoding="utf-8")
        errors = check_test_tree(root)
        self.assertTrue(any("tests_js/bad.test.mjs" in e for e in errors), errors)
        self.assertTrue(any("tests/test_bad.py" in e for e in errors), errors)

    def test_translations_parity_duplicates_and_undeclared_keys(self):
        root = self._make_root()
        comp = root / "custom_components/nightscout_extended"
        (comp / "translations").mkdir(parents=True)
        payload = {
            "config": {"error": {"invalid_url": "Bad"}, "abort": {}},
            "options": {"error": {}},
            "entity": {"sensor": {"glucose": {"name": "Glucose"}}, "calendar": {"treatments": {"name": "T"}}},
            "issues": {"thresholds_invalid": {"title": "Bad"}},
            "exceptions": {"calendar_read_failed": {"message": "Fail"}},
        }
        (comp / "strings.json").write_text(json.dumps(payload), encoding="utf-8")
        (comp / "translations/en.json").write_text(json.dumps(payload), encoding="utf-8")
        (comp / "api.py").write_text('def f():\n    raise CalendarReadError("calendar_read_failed")\n',
                                      encoding="utf-8")
        self.assertEqual(check_translations(root), [])

        # Mismatch between strings.json and en.json.
        mismatch = {**payload, "issues": {"other": {"title": "Other"}}}
        (comp / "translations/en.json").write_text(json.dumps(mismatch), encoding="utf-8")
        self.assertTrue(any("differ" in e for e in check_translations(root)))

        # Duplicate JSON key.
        (comp / "translations/en.json").write_text('{"a": 1, "a": 2}', encoding="utf-8")
        self.assertTrue(any("duplicate JSON key" in e for e in check_translations(root)))

        # Missing translation_key / AgeSignal / CalendarReadError.
        (comp / "translations/en.json").write_text(json.dumps(payload), encoding="utf-8")
        (comp / "sensor.py").write_text('f(translation_key="missing_key")\n', encoding="utf-8")
        (comp / "age.py").write_text('AGE_SIGNALS = (AgeSignal("missing_age", "xage"),)\n', encoding="utf-8")
        (comp / "api.py").write_text('def f():\n    raise CalendarReadError("missing_exc")\n', encoding="utf-8")
        errs = check_translations(root)
        self.assertTrue(any("missing_key" in e for e in errs), errs)
        self.assertTrue(any("missing_age" in e for e in errs), errs)
        self.assertTrue(any("missing_exc" in e for e in errs), errs)

    def test_version_and_changelog_alignment(self):
        root = self._make_root()
        (root / "custom_components/nightscout_extended/www").mkdir(parents=True)
        (root / ".github/scripts").mkdir(parents=True)
        shutil.copyfile(
            Path(".github/scripts/changelog-section.sh"),
            root / ".github/scripts/changelog-section.sh",
        )
        (root / "custom_components/nightscout_extended/manifest.json").write_text(
            json.dumps({"version": "1.2.3"}), encoding="utf-8"
        )
        (root / "custom_components/nightscout_extended/www/nightscout-glucose-card.js").write_text(
            'export const CARD_VERSION = "1.2.3";\n', encoding="utf-8"
        )
        (root / "CHANGELOG.md").write_text("## [1.2.3] - 2026-12-30\n- Fixed bug.\n", encoding="utf-8")
        self.assertEqual(check_version_and_changelog(root), [])

        (root / "custom_components/nightscout_extended/www/nightscout-glucose-card.js").write_text(
            'export const CARD_VERSION = "1.2.2";\n', encoding="utf-8"
        )
        self.assertTrue(any("CARD_VERSION" in e for e in check_version_and_changelog(root)))

        (root / "custom_components/nightscout_extended/www/nightscout-glucose-card.js").write_text(
            'export const CARD_VERSION = "1.2.3";\n', encoding="utf-8"
        )
        (root / "CHANGELOG.md").write_text("## [1.0.0] - 2026-01-01\n- Old.\n", encoding="utf-8")
        self.assertTrue(any("CHANGELOG.md" in e for e in check_version_and_changelog(root)))


if __name__ == "__main__":
    unittest.main()
