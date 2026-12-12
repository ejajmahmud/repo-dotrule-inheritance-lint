"""Repo Dotrule Inheritance Lint: cross-file agent instruction linter and token auditor."""
from .core import (
    DotruleAuditReport,
    DotruleLinter,
    LintError,
    LintIssue,
    LintSeverity,
    RuleDirective,
    RuleSourceKind,
)

__version__ = "0.1.0"
__all__ = [
    "DotruleAuditReport",
    "DotruleLinter",
    "LintError",
    "LintIssue",
    "LintSeverity",
    "RuleDirective",
    "RuleSourceKind",
]
