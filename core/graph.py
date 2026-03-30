import ast
import json
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

import networkx as nx


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class FileNode:
    path: str
    language: str
    functions: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)


# ── Dependency Graph ──────────────────────────────────────────────────────────

class DependencyGraph:
    def __init__(self, repo_path: str):
        self.repo_path = Path(repo_path).resolve()
        self.graph = nx.DiGraph()
        self._file_nodes: dict[str, FileNode] = {}

    # ── AST parsing for Python ────────────────────────────────────────────────

    def _parse_python_file(self, filepath: Path) -> FileNode:
        node = FileNode(
            path=str(filepath.relative_to(self.repo_path)),
            language="python",
        )
        try:
            source = filepath.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(source)

            for item in ast.walk(tree):
                # Collect function/method names
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    node.functions.append(item.name)

                # Collect imports
                elif isinstance(item, ast.Import):
                    for alias in item.names:
                        node.imports.append(alias.name)

                elif isinstance(item, ast.ImportFrom):
                    if item.module:
                        node.imports.append(item.module)

        except Exception as e:
            print(f"[Graph] Parse error on {filepath}: {e}")
        return node

    # ── Build graph ───────────────────────────────────────────────────────────

    def build(self) -> nx.DiGraph:
        """Walk repo, parse all Python files, build directed dependency graph."""
        py_files = [
            f for f in self.repo_path.rglob("*.py")
            if "venv" not in f.parts
            and not any(part.startswith(".") for part in f.parts)
        ]

        print(f"[Graph] Building dependency graph for {len(py_files)} file(s)...")

        # First pass — parse all files
        for filepath in py_files:
            node = self._parse_python_file(filepath)
            rel = node.path
            self._file_nodes[rel] = node
            self.graph.add_node(rel, functions=node.functions, imports=node.imports)

        # Second pass — connect edges based on imports
        module_to_file = self._build_module_map()

        for rel, node in self._file_nodes.items():
            for imp in node.imports:
                target = module_to_file.get(imp)
                if target and target != rel:
                    self.graph.add_edge(rel, target)

        print(f"[Graph] Graph built: {self.graph.number_of_nodes()} nodes, "
              f"{self.graph.number_of_edges()} edges.")
        return self.graph

    def _build_module_map(self) -> dict[str, str]:
        """Map module names to relative file paths."""
        module_map = {}
        for rel in self._file_nodes:
            # Convert path to module name: agents/scanner.py -> agents.scanner
            module_name = rel.replace("/", ".").replace("\\", ".").removesuffix(".py")
            module_map[module_name] = rel
            # Also map just the filename stem for local imports
            stem = Path(rel).stem
            module_map[stem] = rel
        return module_map

    # ── Impact radius ─────────────────────────────────────────────────────────

    def get_impact_radius(self, filepath: str) -> dict:
        """
        For a given file, return:
        - direct_dependents: files that directly import this file
        - transitive_dependents: all files affected if this file changes
        - impact_score: integer risk score
        - risk_level: low / medium / high
        """
        rel = str(Path(filepath).relative_to(self.repo_path)) \
            if Path(filepath).is_absolute() else filepath

        if rel not in self.graph:
            return {
                "file": rel,
                "direct_dependents": [],
                "transitive_dependents": [],
                "impact_score": 0,
                "risk_level": "low",
            }

        # Files that directly import this file
        direct = list(self.graph.predecessors(rel))

        # All ancestors (transitive)
        try:
            transitive = list(nx.ancestors(self.graph, rel))
        except Exception:
            transitive = []

        impact_score = len(direct) * 2 + len(transitive)
        risk_level = (
            "high"   if impact_score >= 10 else
            "medium" if impact_score >= 4  else
            "low"
        )

        return {
            "file": rel,
            "direct_dependents": direct,
            "transitive_dependents": transitive,
            "impact_score": impact_score,
            "risk_level": risk_level,
        }

    def get_all_impact_radii(self) -> dict[str, dict]:
        """Return impact radius for every file in the graph."""
        return {rel: self.get_impact_radius(rel) for rel in self._file_nodes}

    # ── Function call map ─────────────────────────────────────────────────────

    def get_function_map(self) -> dict[str, list[str]]:
        """Return {file: [list of functions defined in it]}"""
        return {
            rel: node.functions
            for rel, node in self._file_nodes.items()
        }

    # ── Serialization ─────────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        return {
            "nodes": list(self.graph.nodes(data=True)),
            "edges": list(self.graph.edges()),
            "impact_radii": self.get_all_impact_radii(),
            "function_map": self.get_function_map(),
        }

    def save(self, output_path: str = "graph.json"):
        data = self.to_dict()
        with open(output_path, "w") as f:
            json.dump(data, f, indent=2)
        print(f"[Graph] Saved to {output_path}")


# ── CLI test ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    repo = sys.argv[1] if len(sys.argv) > 1 else "."
    dg = DependencyGraph(repo)
    dg.build()

    print("\n── Impact Radii ──────────────────────────────────────────")
    radii = dg.get_all_impact_radii()
    for filepath, radius in sorted(radii.items(), key=lambda x: -x[1]["impact_score"]):
        if radius["impact_score"] > 0:
            print(f"\n  {filepath}")
            print(f"    Risk       : {radius['risk_level'].upper()}")
            print(f"    Score      : {radius['impact_score']}")
            print(f"    Direct     : {radius['direct_dependents']}")
            print(f"    Transitive : {radius['transitive_dependents']}")

    print("\n── Function Map ──────────────────────────────────────────")
    for filepath, fns in dg.get_function_map().items():
        if fns:
            print(f"  {filepath}: {fns}")

    dg.save("graph.json")