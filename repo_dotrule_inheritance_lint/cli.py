"""CLI for Repo Dotrule Inheritance Lint."""
import argparse
import json
from typing import List, Optional
from .core import DotruleLinter


def _demo_tree() -> dict:
    return {
        "AGENTS.md": "# Root Rules\n- Always use pytest for unit tests.\n- Inspect `src/runner.py` first.\n",
        "services/CLAUDE.md": "# Service Rules\n- Never use pytest here; use unittest.\n- See `src/deleted_file.py`.\n",
        "src/runner.py": "def run(): pass\n",
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Lint .cursorrules, AGENTS.md, CLAUDE.md, and GEMINI.md inheritance")
    parser.add_argument("--repo", help="Path to repository root directory")
    parser.add_argument("--max-tokens", type=int, default=4000, help="Maximum combined dotrule token budget")
    args = parser.parse_args(argv)

    linter = DotruleLinter(max_token_budget=args.max_tokens)
    if args.repo:
        report = linter.lint_directory(args.repo)
    else:
        report = linter.lint_virtual_tree(_demo_tree())

    print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
