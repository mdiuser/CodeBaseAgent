import os
import json
import subprocess
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

import git
import radon.complexity as radon_cc
import radon.metrics as radon_mi
from radon.visitors import ComplexityVisitor
from vulture import Vulture
from tree_sitter_languages import get_language, get_parser


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class Issue:
    file: str
    line: int
    issue_type: str        # "complexity" | "dead_code" | "duplicate" | "style"
    severity: str          # "low" | "medium" | "high"
    description: str
    language: str = "python"
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "file": self.file,
            "line": self.line,
            "issue_type": self.issue_type,
            "severity": self.severity,
            "description": self.description,
            "language": self.language,
            "extra": self.extra,
        }


# ── Language map for tree-sitter ──────────────────────────────────────────────

EXTENSION_TO_LANGUAGE = {
    ".py":   "python",
    ".js":   "javascript",
    ".ts":   "typescript",
    ".go":   "go",
    ".rs":   "rust",
}


# ── Scanner ───────────────────────────────────────────────────────────────────

class Scanner:
    def __init__(self, repo_path: str):
        self.repo_path = Path(repo_path).resolve()
        self.repo = git.Repo(self.repo_path)

    # ── Git: get changed files since last commit ──────────────────────────────

    def get_changed_files(self) -> list[Path]:
        """Return files changed since last commit. Falls back to all files."""
        try:
            diff = self.repo.index.diff("HEAD") + self.repo.index.diff(None)
            changed = [self.repo_path / item.a_path for item in diff]

            # Also include untracked files
            untracked = [self.repo_path / f for f in self.repo.untracked_files]
            all_files = list(set(changed + untracked))

            # Filter to supported extensions only
            supported = [
                f for f in all_files
                if f.suffix in EXTENSION_TO_LANGUAGE and f.exists()
            ]

            if not supported:
                print("[Scanner] No changed files found, scanning all supported files.")
                return self._get_all_files()

            return supported

        except Exception as e:
            print(f"[Scanner] Git diff failed ({e}), scanning all files.")
            return self._get_all_files()

    def _get_all_files(self) -> list[Path]:
        files = []
        for ext in EXTENSION_TO_LANGUAGE:
            files.extend(self.repo_path.rglob(f"*{ext}"))
        # Skip venv and hidden dirs
        return [
            f for f in files
            if "venv" not in f.parts
            and "node_modules" not in f.parts
            and not any(part.startswith(".") for part in f.parts)
        ]

    # ── Radon: cyclomatic complexity ──────────────────────────────────────────

    def _analyze_complexity(self, filepath: Path) -> list[Issue]:
        issues = []
        if filepath.suffix != ".py":
            return issues
        try:
            source = filepath.read_text(encoding="utf-8", errors="ignore")
            results = ComplexityVisitor.from_code(source)
            for block in results.functions + results.classes:
                complexity = block.complexity
                if complexity >= 10:
                    severity = "high" if complexity >= 20 else "medium"
                    issues.append(Issue(
                        file=str(filepath.relative_to(self.repo_path)),
                        line=block.lineno,
                        issue_type="complexity",
                        severity=severity,
                        description=(
                            f"'{block.name}' has cyclomatic complexity {complexity} "
                            f"({'very high' if complexity >= 20 else 'high'}, threshold=10)"
                        ),
                        language="python",
                        extra={"complexity": complexity, "block": block.name},
                    ))
        except Exception as e:
            print(f"[Scanner] Radon error on {filepath}: {e}")
        return issues

    # ── Vulture: dead code ────────────────────────────────────────────────────

    def _analyze_dead_code(self, filepath: Path) -> list[Issue]:
        issues = []
        if filepath.suffix != ".py":
            return issues
        try:
            v = Vulture()
            v.scavenge([str(filepath)])
            for item in v.get_unused_code():
                issues.append(Issue(
                    file=str(filepath.relative_to(self.repo_path)),
                    line=item.first_lineno,
                    issue_type="dead_code",
                    severity="low",
                    description=f"Unused {item.typ}: '{item.name}'",
                    language="python",
                    extra={"name": item.name, "typ": item.typ},
                ))
        except Exception as e:
            print(f"[Scanner] Vulture error on {filepath}: {e}")
        return issues

    # ── tree-sitter: multi-language AST checks ────────────────────────────────

    def _analyze_ast(self, filepath: Path) -> list[Issue]:
        issues = []
        lang_name = EXTENSION_TO_LANGUAGE.get(filepath.suffix)
        if not lang_name:
            return issues
        try:
            parser = get_parser(lang_name)
            source = filepath.read_bytes()
            tree = parser.parse(source)
            lines = source.decode("utf-8", errors="ignore").splitlines()

            # Check 1: deeply nested functions (nesting > 4)
            issues += self._check_nesting(tree, filepath, lines, lang_name)

            # Check 2: very long functions (> 60 lines)
            issues += self._check_long_functions(tree, filepath, lines, lang_name)

        except Exception as e:
            print(f"[Scanner] tree-sitter error on {filepath}: {e}")
        return issues

    def _check_nesting(self, tree, filepath, lines, lang_name) -> list[Issue]:
        issues = []
        source_lines = lines

        def get_depth(node, depth=0):
            if node.type in ("if_statement", "for_statement", "while_statement",
                             "try_statement", "with_statement"):
                depth += 1
            if depth > 4:
                issues.append(Issue(
                    file=str(filepath.relative_to(self.repo_path)),
                    line=node.start_point[0] + 1,
                    issue_type="style",
                    severity="medium",
                    description=f"Deeply nested block (depth {depth}) — consider refactoring",
                    language=lang_name,
                    extra={"depth": depth},
                ))
                return  # don't recurse further, already flagged
            for child in node.children:
                get_depth(child, depth)

        get_depth(tree.root_node)
        return issues

    def _check_long_functions(self, tree, filepath, lines, lang_name) -> list[Issue]:
        issues = []
        fn_types = {
            "python": ["function_definition"],
            "javascript": ["function_declaration", "arrow_function", "method_definition"],
            "typescript": ["function_declaration", "arrow_function", "method_definition"],
            "go": ["function_declaration", "method_declaration"],
            "rust": ["function_item"],
        }
        target_types = fn_types.get(lang_name, [])

        def walk(node):
            if node.type in target_types:
                start = node.start_point[0]
                end = node.end_point[0]
                length = end - start
                if length > 60:
                    # Try to get function name
                    name = "unknown"
                    for child in node.children:
                        if child.type == "identifier":
                            name = child.text.decode("utf-8", errors="ignore")
                            break
                    issues.append(Issue(
                        file=str(filepath.relative_to(self.repo_path)),
                        line=start + 1,
                        issue_type="style",
                        severity="low",
                        description=(
                            f"Function '{name}' is {length} lines long — "
                            f"consider breaking it up (threshold=60)"
                        ),
                        language=lang_name,
                        extra={"length": length, "name": name},
                    ))
            for child in node.children:
                walk(child)

        walk(tree.root_node)
        return issues

    # ── Main scan ─────────────────────────────────────────────────────────────

    def scan(self, full_scan: bool = False) -> list[Issue]:
        files = self._get_all_files() if full_scan else self.get_changed_files()
        print(f"[Scanner] Scanning {len(files)} file(s)...")

        all_issues: list[Issue] = []
        for filepath in files:
            print(f"  → {filepath.relative_to(self.repo_path)}")
            all_issues += self._analyze_complexity(filepath)
            all_issues += self._analyze_dead_code(filepath)
            all_issues += self._analyze_ast(filepath)

        print(f"[Scanner] Found {len(all_issues)} issue(s).")
        return all_issues


# ── CLI test ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    repo = sys.argv[1] if len(sys.argv) > 1 else "."
    scanner = Scanner(repo)
    issues = scanner.scan(full_scan=True)

    print("\n── Issue Report ──────────────────────────────────────────")
    for i, issue in enumerate(issues, 1):
        print(f"\n[{i}] {issue.severity.upper()} | {issue.issue_type}")
        print(f"     File : {issue.file}:{issue.line}")
        print(f"     Desc : {issue.description}")

    print(f"\nTotal: {len(issues)} issue(s) found.")

    # Dump to JSON for other agents to consume
    out = [i.to_dict() for i in issues]
    with open("scan_results.json", "w") as f:
        json.dump(out, f, indent=2)
    print("Results saved to scan_results.json")