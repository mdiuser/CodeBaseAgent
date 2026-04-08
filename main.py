import sys
import json
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import config

from agents.scanner import Scanner
from agents.planner import PlannerAgent, Plan, PlanItem
from agents.coder import CoderAgent, QuotaExhaustedException
from agents.reviewer import ReviewerAgent
from agents.test_writer import TestWriterAgent
from core.graph import DependencyGraph
from core.git_manager import GitManager
from core.patcher import Patcher
from core.executor import Executor
from core.terminal import Terminal
from memory.chroma import CodebaseRAG
from memory.sqlite import SQLiteMemory, IssueRecord, FixRecord
from scheduler.jobs import ScanScheduler


# ── Pipeline ──────────────────────────────────────────────────────────────────

class CodebaseAgent:
    def __init__(self, repo_path: str):
        self.repo_path = Path(repo_path).resolve()
        config.validate()

        # Core
        self.git = GitManager(str(self.repo_path))
        self.patcher = Patcher(str(self.repo_path))
        self.executor = Executor(str(self.repo_path))
        self.terminal = Terminal(str(self.repo_path))

        # Memory
        self.mem = SQLiteMemory()
        self.rag = CodebaseRAG(str(self.repo_path))

        # Agents
        self.planner = PlannerAgent()
        self.coder = CoderAgent()
        self.reviewer = ReviewerAgent()
        self.test_writer = TestWriterAgent()

        # Scheduler
        self.scheduler = ScanScheduler(str(self.repo_path))

        print(f"[Main] CodebaseAgent initialized for: {self.repo_path}")

    # ── Step 1: Scan ──────────────────────────────────────────────────────────

    def scan(self, full_scan: bool = False) -> dict:
        """Run full scan pipeline. Returns scan results dict."""
        return self.scheduler.run_now(full_scan=full_scan)

    # ── Step 2: Plan ──────────────────────────────────────────────────────────

    def plan(self, scan_results: dict) -> Plan:
        """Build prioritized fix plan from scan results."""
        issues = scan_results.get("issues", [])
        impact_radii = scan_results.get("impact_radii", {})
        scan_id = scan_results.get("scan_id", "unknown")

        # Get rejection history
        rejections = self.mem.get_rejections()

        # Get RAG context for all issues combined
        rag_context = []
        for issue in issues[:5]:  # top 5 for context
            hits = self.rag.search_for_issue(issue, n_results=2)
            rag_context.extend(hits)

        plan = self.planner.plan(
            scan_id=scan_id,
            issues=issues,
            impact_radii=impact_radii,
            rag_context=rag_context,
            rejections=rejections,
        )

        # Save plan to JSON
        plan_path = self.repo_path / "data" / "last_plan.json"
        plan_path.write_text(json.dumps(plan.to_dict(), indent=2))
        print(f"[Main] Plan saved to {plan_path}")

        return plan

    # ── Step 3: Fix single issue ──────────────────────────────────────────────

    def fix_issue(self, issue: dict, scan_id: str) -> dict:
        """
        Run the full fix pipeline for a single issue.
        Returns result dict with status, diff, test results.

        Flow:
        1. Create git branch
        2. Snapshot file
        3. Coder → Reviewer loop
        4. Apply patch
        5. Write tests
        6. Run tests (self-healing)
        7. Return result for user approval
        """
        filepath = issue.get("file", "")
        result = {
            "issue": issue,
            "scan_id": scan_id,
            "fix_branch": None,
            "status": "failed",
            "diff": "",
            "explanation": "",
            "test_file": "",
            "test_result": None,
            "error": "",
            "fix_id": None,
        }

        # Create fix branch
        branch = self.git.create_fix_branch(scan_id[:8])
        result["fix_branch"] = branch

        # Snapshot original
        self.git.snapshot(filepath)
        original_code = self.git.read_file(filepath) or ""

        try:
            # Get RAG context for this issue
            rag_context = self.rag.search_for_issue(issue, n_results=5)

            # Coder → Reviewer loop
            print(f"\n[Main] Starting Coder→Reviewer loop for {filepath}...")
            final_review, fixed_code = self.reviewer.review_loop(
                issue=issue,
                coder=self.coder,
                repo_path=str(self.repo_path),
                rag_context=rag_context,
                max_iterations=config.MAX_REVIEW_ITERATIONS,
            )

            if not fixed_code:
                result["error"] = "No fix generated after review loop."
                self.git.rollback_branch(branch, "master")
                return result

            result["explanation"] = final_review.feedback

            # Apply patch via libcst
            print(f"[Main] Applying patch to {filepath}...")
            patch_result = self.patcher.patch_full_file(filepath, fixed_code)

            if not patch_result.success:
                result["error"] = f"Patch failed: {patch_result.error}"
                self.git.rollback_file(filepath)
                self.git.rollback_branch(branch, "master")
                return result

            # Generate diff for UI
            result["diff"] = self.git.get_file_diff(original_code, patch_result.patched_code)

            # Write tests
            print(f"[Main] Writing tests for {filepath}...")
            test_result = self.test_writer.write_tests(
                repo_path=str(self.repo_path),
                source_file=filepath,
                write_to_disk=True,
            )
            result["test_file"] = test_result.test_file

            # Run tests with self-healing
            print(f"[Main] Running tests...")

            def heal_fn(test_res, attempt):
                """Self-healing: ask Gemini Flash to fix the failing fix."""
                failure_info = test_res.failure_details()
                heal_issue = dict(issue)
                heal_issue["description"] = (
                    f"Fix caused test failures: {failure_info[:200]}"
                )
                heal_result = self.coder.generate_fix(
                    repo_path=str(self.repo_path),
                    issue=heal_issue,
                    rag_context=rag_context,
                )
                if heal_result.success:
                    self.patcher.patch_full_file(filepath, heal_result.generated_code)
                    return True
                return False

            healing = self.executor.run_with_healing(
                test_path=str(self.repo_path / "tests"),
                max_attempts=config.MAX_HEAL_ATTEMPTS,
                heal_fn=heal_fn,
            )

            result["test_result"] = healing.final_result.to_dict() \
                if hasattr(healing.final_result, "to_dict") \
                else {"passed": healing.final_result.passed,
                      "summary": healing.final_result.summary()}

            if healing.final_result.passed:
                result["status"] = "ready_for_approval"
                print(f"[Main] Fix ready for approval. Tests passed.")
            else:
                result["status"] = "tests_failed"
                result["error"] = healing.final_result.failure_details()
                print(f"[Main] Tests failed after {healing.attempts} attempt(s). Rolling back.")
                self.git.rollback_file(filepath)
                self.git.rollback_branch(branch, "master")

            # Save fix to SQLite
            fix_record = FixRecord(
                issue_id=issue.get("id", 0),
                scan_id=scan_id,
                file=filepath,
                original_code=original_code,
                fixed_code=patch_result.patched_code,
                fix_description=result["explanation"],
                status=result["status"],
                test_result="passed" if healing.final_result.passed else "failed",
            )
            result["fix_id"] = self.mem.save_fix(fix_record)

            return result

        except QuotaExhaustedException:
            self.git.rollback_branch(branch, "master")
            raise  # propagate up to stop the auto-fix loop
        except Exception as e:
            print(f"[Main] Fix pipeline error: {e}")
            self.git.rollback_file(filepath)
            try:
                self.git.rollback_branch(branch, "master")
            except Exception:
                pass
            result["error"] = str(e)
            return result

    # ── Step 4: Merge approved fix ────────────────────────────────────────────

    def apply_fix(self, fix_branch: str, fix_id: int, issue_id: int):
        """
        Called after user approves fix in UI.
        Stages, commits, and merges the fix branch into master.
        """
        print(f"[Main] Applying approved fix: branch={fix_branch}")
        self.git.checkout_branch(fix_branch)
        self.git.stage_all()
        self.git.commit(f"Agent fix: {fix_branch}")
        success = self.git.merge_branch(fix_branch, "master")

        if success:
            self.mem.update_fix_status(fix_id, "applied", "passed")
            if issue_id:
                self.mem.update_issue_status(issue_id, "fixed")
            self.git.delete_branch(fix_branch, force=True)
            print(f"[Main] Fix applied and merged successfully.")
        else:
            print(f"[Main] Merge failed.")

        return success

    # ── Step 5: Reject fix ────────────────────────────────────────────────────

    def reject_fix(self, issue: dict, fix_branch: str, fix_id: int, reason: str = ""):
        """Called when user rejects a fix in UI."""
        self.git.rollback_branch(fix_branch, "master")
        self.mem.save_rejection(
            file=issue.get("file", ""),
            issue_type=issue.get("issue_type", ""),
            description=issue.get("description", ""),
            reason=reason,
        )
        if fix_id:
            self.mem.update_fix_status(fix_id, "rolled_back")
        print(f"[Main] Fix rejected and logged to memory.")

    # ── Stats ─────────────────────────────────────────────────────────────────

    def stats(self) -> dict:
        return self.mem.get_stats()


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Codebase Self-Evolving Agent")
    parser.add_argument("repo", help="Path to the repository")
    parser.add_argument("--scan", action="store_true", help="Run a scan")
    parser.add_argument("--full", action="store_true", help="Full scan (not just changed files)")
    parser.add_argument("--plan", action="store_true", help="Generate fix plan after scan")
    parser.add_argument("--stats", action="store_true", help="Show stats")
    args = parser.parse_args()

    agent = CodebaseAgent(args.repo)

    if args.stats:
        print(f"\n── Stats ─────────────────────────────────────────────────")
        stats = agent.stats()
        for k, v in stats.items():
            print(f"  {k}: {v}")

    if args.scan or args.plan:
        print("\n── Running Scan ──────────────────────────────────────────")
        scan_results = agent.scan(full_scan=args.full)
        print(f"Found {scan_results['total_issues']} issue(s).")

        if args.plan:
            print("\n── Generating Plan ───────────────────────────────────────")
            plan = agent.plan(scan_results)
            print(f"\nSummary  : {plan.summary}")
            print(f"Actionable: {len(plan.actionable())}")
            print(f"Skipped  : {len(plan.skipped)}")
            print("\nTop 5 items:")
            for item in plan.actionable()[:5]:
                print(f"  [{item.priority_score}] {item.severity.upper()} "
                      f"{item.file}:{item.line} — {item.description[:60]}")
