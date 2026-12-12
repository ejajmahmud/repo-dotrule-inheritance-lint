"""Core parser, contradiction detector, stale-ref auditor, and token estimator for dotrules."""
from dataclasses import dataclass, field
from enum import Enum
import math
import os
import posixpath
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


class RuleSourceKind(str, Enum):
    CURSORRULES = ".cursorrules"
    AGENTS_MD = "AGENTS.md"
    CLAUDE_MD = "CLAUDE.md"
    GEMINI_MD = "GEMINI.md"


class LintSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class LintError(ValueError):
    """Raised on invalid linter configuration or unreadable directory path."""


_RULE_FILENAMES: Dict[str, RuleSourceKind] = {
    ".cursorrules": RuleSourceKind.CURSORRULES,
    "AGENTS.md": RuleSourceKind.AGENTS_MD,
    "CLAUDE.md": RuleSourceKind.CLAUDE_MD,
    "GEMINI.md": RuleSourceKind.GEMINI_MD,
}


@dataclass
class RuleDirective:
    source_path: str
    directory: str
    source_kind: RuleSourceKind
    line_no: int
    raw_text: str
    polarity: str  # "require" | "forbid" | "neutral"
    topic: str
    referenced_paths: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_path": self.source_path,
            "directory": self.directory,
            "source_kind": self.source_kind.value,
            "line_no": self.line_no,
            "raw_text": self.raw_text,
            "polarity": self.polarity,
            "topic": self.topic,
            "referenced_paths": list(self.referenced_paths),
        }


@dataclass
class LintIssue:
    severity: LintSeverity
    code: str
    message: str
    source_path: str
    line_no: int
    related_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "severity": self.severity.value,
            "code": self.code,
            "message": self.message,
            "source_path": self.source_path,
            "line_no": self.line_no,
            "related_path": self.related_path,
        }


@dataclass
class DotruleAuditReport:
    files_scanned: List[str]
    directives_count: int
    total_chars: int
    estimated_tokens: int
    max_token_budget: int
    issues: List[LintIssue]
    effective_chain_by_dir: Dict[str, List[str]]
    passed: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "files_scanned": list(self.files_scanned),
            "directives_count": self.directives_count,
            "total_chars": self.total_chars,
            "estimated_tokens": self.estimated_tokens,
            "max_token_budget": self.max_token_budget,
            "issues": [i.to_dict() for i in self.issues],
            "effective_chain_by_dir": dict(self.effective_chain_by_dir),
            "passed": self.passed,
        }


_REQUIRE_RE = re.compile(r"\b(?:always|must|prefer|only\s+use|use)\s+(?:use\s+|run\s+)?([a-z0-9_.\-]+(?:\s+[a-z0-9_.\-]+)?)", re.I)
_FORBID_RE = re.compile(r"\b(?:never|do\s+not|don't|avoid|forbid|ban|must\s+not)\s+(?:use\s+|run\s+)?([a-z0-9_.\-]+(?:\s+[a-z0-9_.\-]+)?)", re.I)
_BACKTICK_PATH_RE = re.compile(r"`([A-Za-z0-9_.\-/]+/[A-Za-z0-9_.\-/]+|[A-Za-z0-9_.\-]+\.(?:py|ts|tsx|js|json|yaml|yml|md|toml|sh))`")
_STOP_TOPICS = {"the", "a", "an", "to", "for", "with", "in", "on", "of", "and", "or", "it", "this", "that", "use", "run"}


def _norm_rel(path: str) -> str:
    p = path.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
    return p


def _dir_of(rel_path: str) -> str:
    d = posixpath.dirname(rel_path)
    return d if d else "."


def _is_ancestor_dir(ancestor: str, child: str) -> bool:
    if ancestor == ".":
        return True
    if ancestor == child:
        return True
    return child.startswith(ancestor + "/")


def _extract_topic_and_polarity(line: str) -> Tuple[str, str]:
    cleaned = line.strip().lstrip("-*#> ").strip()
    if not cleaned:
        return ("neutral", "")
    m_forbid = _FORBID_RE.search(cleaned)
    if m_forbid:
        words = [w.lower() for w in m_forbid.group(1).split() if w.lower() not in _STOP_TOPICS]
        if words:
            return ("forbid", words[0])
    m_req = _REQUIRE_RE.search(cleaned)
    if m_req:
        words = [w.lower() for w in m_req.group(1).split() if w.lower() not in _STOP_TOPICS]
        if words:
            return ("require", words[0])
    return ("neutral", "")


class DotruleLinter:
    """Lints agent instruction files for inheritance conflicts, stale refs, and token budget."""

    def __init__(self, max_token_budget: int = 4000, chars_per_token: float = 4.0) -> None:
        if max_token_budget < 1 or chars_per_token <= 0:
            raise LintError("max_token_budget must be >= 1 and chars_per_token > 0")
        self.max_token_budget = max_token_budget
        self.chars_per_token = chars_per_token

    def lint_virtual_tree(self, repo_files: Dict[str, str]) -> DotruleAuditReport:
        """Lint an in-memory map of relative repo paths -> file contents."""
        norm_map: Dict[str, str] = {_norm_rel(k): v for k, v in repo_files.items()}
        all_paths: Set[str] = set(norm_map.keys())
        all_dirs: Set[str] = {_dir_of(p) for p in all_paths}

        rule_paths = sorted(
            [p for p in all_paths if posixpath.basename(p) in _RULE_FILENAMES],
            key=lambda p: (0 if _dir_of(p) == "." else _dir_of(p).count("/") + 1, p),
        )

        directives: List[RuleDirective] = []
        issues: List[LintIssue] = []
        total_chars = 0

        for rp in rule_paths:
            content = norm_map[rp]
            total_chars += len(content)
            kind = _RULE_FILENAMES[posixpath.basename(rp)]
            rdir = _dir_of(rp)
            if not content.strip():
                issues.append(
                    LintIssue(LintSeverity.WARNING, "EMPTY_RULE_FILE", f"{rp} is empty", rp, 1)
                )
                continue

            for idx, raw_line in enumerate(content.splitlines(), start=1):
                refs = _BACKTICK_PATH_RE.findall(raw_line)
                for ref in refs:
                    cand = _norm_rel(ref)
                    if cand.startswith("http"):
                        continue
                    rel_to_dir = _norm_rel(posixpath.join(rdir, cand)) if rdir != "." else cand
                    if cand not in all_paths and rel_to_dir not in all_paths:
                        issues.append(
                            LintIssue(
                                severity=LintSeverity.ERROR,
                                code="STALE_PATH_REF",
                                message=f"Referenced path {ref!r} does not exist in repository",
                                source_path=rp,
                                line_no=idx,
                                related_path=ref,
                            )
                        )

                polarity, topic = _extract_topic_and_polarity(raw_line)
                if topic:
                    directives.append(
                        RuleDirective(
                            source_path=rp,
                            directory=rdir,
                            source_kind=kind,
                            line_no=idx,
                            raw_text=raw_line.strip(),
                            polarity=polarity,
                            topic=topic,
                            referenced_paths=refs,
                        )
                    )

        # Detect contradictions along inheritance chains (ancestor/same-dir require vs forbid on same topic)
        by_topic: Dict[str, List[RuleDirective]] = {}
        for d in directives:
            by_topic.setdefault(d.topic, []).append(d)

        seen_clashes: Set[Tuple[str, int, str, int]] = set()
        for topic, group in sorted(by_topic.items()):
            requires = [d for d in group if d.polarity == "require"]
            forbids = [d for d in group if d.polarity == "forbid"]
            for req in requires:
                for frb in forbids:
                    if _is_ancestor_dir(req.directory, frb.directory) or _is_ancestor_dir(frb.directory, req.directory):
                        key = (req.source_path, req.line_no, frb.source_path, frb.line_no)
                        if key in seen_clashes:
                            continue
                        seen_clashes.add(key)
                        issues.append(
                            LintIssue(
                                severity=LintSeverity.ERROR,
                                code="CONTRADICTORY_DIRECTIVE",
                                message=(
                                    f"Contradictory directives for {topic!r}: "
                                    f"{req.source_path}:{req.line_no} requires vs "
                                    f"{frb.source_path}:{frb.line_no} forbids"
                                ),
                                source_path=frb.source_path,
                                line_no=frb.line_no,
                                related_path=req.source_path,
                            )
                        )

        est_tokens = int(math.ceil(total_chars / self.chars_per_token)) if total_chars > 0 else 0
        if est_tokens > self.max_token_budget:
            issues.append(
                LintIssue(
                    severity=LintSeverity.WARNING,
                    code="TOKEN_BUDGET_EXCEEDED",
                    message=f"Combined dotrules cost {est_tokens} tokens exceeds budget {self.max_token_budget}",
                    source_path=rule_paths[0] if rule_paths else ".",
                    line_no=1,
                )
            )

        effective_chain: Dict[str, List[str]] = {}
        for d_dir in sorted(all_dirs):
            chain = [rp for rp in rule_paths if _is_ancestor_dir(_dir_of(rp), d_dir)]
            if chain:
                effective_chain[d_dir] = chain

        has_errors = any(i.severity == LintSeverity.ERROR for i in issues)
        return DotruleAuditReport(
            files_scanned=rule_paths,
            directives_count=len(directives),
            total_chars=total_chars,
            estimated_tokens=est_tokens,
            max_token_budget=self.max_token_budget,
            issues=issues,
            effective_chain_by_dir=effective_chain,
            passed=not has_errors,
        )

    def lint_directory(self, root_dir: str) -> DotruleAuditReport:
        """Walk a real repository directory on disk and lint all discovered dotrules."""
        if not os.path.isdir(root_dir):
            raise LintError(f"Directory does not exist: {root_dir!r}")
        repo_files: Dict[str, str] = {}
        for dirpath, dirnames, filenames in os.walk(root_dir):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules", ".venv")]
            for fname in filenames:
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, root_dir).replace("\\", "/")
                if fname in _RULE_FILENAMES:
                    with open(full, "r", encoding="utf-8", errors="replace") as fh:
                        repo_files[rel] = fh.read()
                else:
                    repo_files[rel] = ""
        return self.lint_virtual_tree(repo_files)
