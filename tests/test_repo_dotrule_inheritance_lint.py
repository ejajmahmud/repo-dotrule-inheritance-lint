import contextlib
import io
import json
import os
import tempfile
import unittest
from repo_dotrule_inheritance_lint import (
    DotruleLinter,
    LintError,
    LintSeverity,
)
from repo_dotrule_inheritance_lint.cli import main


class TestRepoDotruleInheritanceLint(unittest.TestCase):
    def test_clean_inheritance_passes(self):
        files = {
            "AGENTS.md": "Always use ruff for linting. Check `src/main.py`.\n",
            "src/CLAUDE.md": "Always use typing annotations in `src/main.py`.\n",
            "src/main.py": "def run() -> None:\n    pass\n",
        }
        rep = DotruleLinter(max_token_budget=1000).lint_virtual_tree(files)
        self.assertTrue(rep.passed)
        self.assertEqual(len(rep.issues), 0)
        self.assertEqual(rep.effective_chain_by_dir["src"], ["AGENTS.md", "src/CLAUDE.md"])

    def test_detects_contradictory_directives_across_hierarchy(self):
        files = {
            "AGENTS.md": "Always use pytest for all test runs.\n",
            "pkg/GEMINI.md": "Never use pytest in this submodule.\n",
            "pkg/mod.py": "",
        }
        rep = DotruleLinter().lint_virtual_tree(files)
        self.assertFalse(rep.passed)
        codes = [i.code for i in rep.issues]
        self.assertIn("CONTRADICTORY_DIRECTIVE", codes)

    def test_flags_stale_file_references(self):
        files = {
            ".cursorrules": "Read `src/nonexistent.py` before patching.\n",
            "src/real.py": "",
        }
        rep = DotruleLinter().lint_virtual_tree(files)
        self.assertFalse(rep.passed)
        self.assertEqual(rep.issues[0].code, "STALE_PATH_REF")
        self.assertEqual(rep.issues[0].related_path, "src/nonexistent.py")

    def test_flags_token_budget_warning_and_empty_file(self):
        files = {
            "AGENTS.md": "Always use dataclasses. " * 40,
            "sub/CLAUDE.md": "   \n",
            "sub/a.py": "",
        }
        rep = DotruleLinter(max_token_budget=50).lint_virtual_tree(files)
        codes = {i.code: i.severity for i in rep.issues}
        self.assertEqual(codes["TOKEN_BUDGET_EXCEEDED"], LintSeverity.WARNING)
        self.assertEqual(codes["EMPTY_RULE_FILE"], LintSeverity.WARNING)
        self.assertTrue(rep.passed)  # warnings only

    def test_lint_real_directory_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "src", "core.py"), "w", encoding="utf-8") as fh:
                fh.write("x = 1\n")
            with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as fh:
                fh.write("Prefer `src/core.py` helpers.\n")
            rep = DotruleLinter().lint_directory(tmp)
            self.assertTrue(rep.passed)
            self.assertEqual(rep.files_scanned, ["AGENTS.md"])

    def test_error_handling_for_bad_config_and_missing_dir(self):
        with self.assertRaises(LintError):
            DotruleLinter(max_token_budget=0)
        with self.assertRaises(LintError):
            DotruleLinter().lint_directory("/definitely/does/not/exist/12345")

    def test_cli_demo_mode_returns_nonzero_on_errors(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 1)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["passed"])
        self.assertGreaterEqual(len(out["issues"]), 2)
