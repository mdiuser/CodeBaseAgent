import sys
import json
import time
import tkinter as tk
from tkinter import filedialog
from pathlib import Path
from datetime import datetime

import streamlit as st

sys.path.insert(0, str(Path(__file__).parent.parent))

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Codebase Self-Evolving Agent",
    page_icon="🧬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Session state defaults ────────────────────────────────────────────────────

def init_state():
    defaults = {
        "agent": None,
        "repo_path": "",
        "scan_results": None,
        "plan": None,
        "active_fix": None,
        "fix_history": [],
        "log": [],
        "auto_fix_running": False,
        "auto_fix_progress": [],
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def pick_folder() -> str:
    """Open a native OS folder picker and return the selected path."""
    root = tk.Tk()
    root.withdraw()
    root.wm_attributes("-topmost", True)
    folder = filedialog.askdirectory(title="Select Repository Folder")
    root.destroy()
    return folder or ""

init_state()


# ── Helpers ───────────────────────────────────────────────────────────────────

def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    st.session_state.log.append(f"[{ts}] {msg}")

def severity_badge(severity: str) -> str:
    colors = {"high": "🔴", "medium": "🟡", "low": "🟢"}
    return colors.get(severity, "⚪")

def load_agent(repo_path: str):
    try:
        import config
        config.validate()
        from main import CodebaseAgent
        st.session_state.agent = CodebaseAgent(repo_path)
        st.session_state.repo_path = repo_path
        log(f"Agent initialized for: {repo_path}")
        return True
    except EnvironmentError as e:
        st.error(f"API keys missing: {e}")
        return False
    except Exception as e:
        st.error(f"Failed to initialize agent: {e}")
        return False

def load_last_scan(repo_path: str) -> dict:
    """Load last scan results from JSON without running agent."""
    scan_file = Path(repo_path) / "data" / "last_scan.json"
    if scan_file.exists():
        return json.loads(scan_file.read_text())
    return {}

def load_last_plan(repo_path: str) -> dict:
    plan_file = Path(repo_path) / "data" / "last_plan.json"
    if plan_file.exists():
        return json.loads(plan_file.read_text())
    return {}


# ── Sidebar ───────────────────────────────────────────────────────────────────

with st.sidebar:
    st.title("🧬 Codebase Agent")
    st.divider()

    # Initialise the text input key once
    if "repo_input_box" not in st.session_state:
        st.session_state.repo_input_box = (
            st.session_state.repo_path
            or str(Path.home() / "Desktop" / "codebase-agent")
        )

    # Folder picker row
    pick_col, _ = st.columns([1, 3])
    with pick_col:
        if st.button("📁 Browse", use_container_width=True):
            picked = pick_folder()
            if picked:
                st.session_state.repo_input_box = picked   # same key as text_input
                st.session_state.repo_path = picked
                st.rerun()

    repo_input = st.text_input(
        "Repository Path",
        placeholder="/path/to/your/repo",
        key="repo_input_box",
    )
    # Keep repo_path in sync with whatever is typed
    st.session_state.repo_path = repo_input

    col1, col2 = st.columns(2)
    with col1:
        if st.button("🔌 Connect", use_container_width=True):
            if repo_input and Path(repo_input).exists():
                with st.spinner("Connecting..."):
                    if load_agent(repo_input):
                        st.success("Connected!")
                        existing = load_last_scan(repo_input)
                        if existing:
                            st.session_state.scan_results = existing
            else:
                st.error("Invalid path.")

    with col2:
        if st.button("📂 Load", use_container_width=True, help="Load last scan without connecting"):
            if repo_input and Path(repo_input).exists():
                st.session_state.repo_path = repo_input
                st.session_state.scan_results = load_last_scan(repo_input)
                if st.session_state.scan_results:
                    st.success(f"Loaded {st.session_state.scan_results.get('total_issues', 0)} issues")
                else:
                    st.warning("No previous scan found.")

    st.divider()

    # Agent status
    if st.session_state.agent:
        st.success("✅ Agent connected")
        stats = st.session_state.agent.stats()
        st.metric("Total scans", stats.get("total_scans", 0))
        st.metric("Issues fixed", stats.get("fixed", 0))
        st.metric("Issues rejected", stats.get("rejected", 0))
    else:
        st.warning("⚠️ Agent not connected")
        st.caption("Connect to enable fix generation.")

    st.divider()

    # Quick actions
    st.subheader("Quick Actions")

    if st.button("🔍 Run Scan", use_container_width=True,
                  disabled=st.session_state.agent is None):
        with st.spinner("Scanning..."):
            try:
                results = st.session_state.agent.scan(full_scan=False)
                st.session_state.scan_results = results
                log(f"Scan complete: {results['total_issues']} issues found.")
                st.success(f"Found {results['total_issues']} issues!")
                st.rerun()
            except Exception as e:
                st.error(f"Scan failed: {e}")

    if st.button("🗺️ Generate Plan", use_container_width=True,
                  disabled=(st.session_state.agent is None or
                             st.session_state.scan_results is None)):
        with st.spinner("Planning..."):
            try:
                plan = st.session_state.agent.plan(st.session_state.scan_results)
                st.session_state.plan = plan
                log(f"Plan generated: {len(plan.actionable())} actionable items.")
                st.success("Plan ready!")
                st.rerun()
            except Exception as e:
                st.error(f"Plan failed: {e}")

    st.divider()

    # Auto-Fix All
    st.subheader("Auto Mode")
    plan_obj = st.session_state.plan
    n_actionable = len(plan_obj.actionable()) if plan_obj else 0

    if st.button(
        f"⚡ Auto-Fix All ({n_actionable} issues)",
        use_container_width=True,
        disabled=(st.session_state.agent is None or plan_obj is None or n_actionable == 0),
        type="primary",
    ):
        scan_id = (st.session_state.scan_results or {}).get("scan_id", "manual")
        items = plan_obj.actionable()
        st.session_state.auto_fix_progress = []
        progress_bar = st.progress(0, text="Starting auto-fix...")

        from agents.coder import QuotaExhaustedException
        quota_exhausted = False

        for idx, item in enumerate(items):
            if quota_exhausted:
                break

            issue = item if isinstance(item, dict) else item.__dict__
            label = f"{issue.get('file')}:{issue.get('line')} [{issue.get('issue_type')}]"
            progress_bar.progress(idx / len(items), text=f"Fixing {label}...")

            try:
                fix_result = st.session_state.agent.fix_issue(issue, scan_id)
                status = fix_result.get("status")

                if status == "ready_for_approval":
                    success = st.session_state.agent.apply_fix(
                        fix_branch=fix_result.get("fix_branch"),
                        fix_id=fix_result.get("fix_id", 0),
                        issue_id=issue.get("id", 0),
                    )
                    entry = {"label": label, "status": "applied" if success else "merge_failed",
                             "explanation": fix_result.get("explanation", "")}
                else:
                    # Check if the failure was due to quota exhaustion
                    err = fix_result.get("error", "")
                    if "QuotaExhausted" in err or ("Both Gemini" in err and "Groq" in err):
                        quota_exhausted = True
                        entry = {"label": label, "status": "quota_exhausted", "explanation": err}
                    else:
                        entry = {"label": label, "status": status, "explanation": err}

            except QuotaExhaustedException as e:
                quota_exhausted = True
                entry = {"label": label, "status": "quota_exhausted", "explanation": str(e)}
            except Exception as e:
                entry = {"label": label, "status": "error", "explanation": str(e)}

            st.session_state.auto_fix_progress.append(entry)
            log(f"Auto-fix {entry['status']}: {label}")

        if quota_exhausted:
            progress_bar.progress(1.0, text="⚠️ Stopped — API quotas exhausted. Try again tomorrow.")
            st.warning("Both Gemini and Groq daily quotas are exhausted. Remaining issues skipped.")
        else:
            progress_bar.progress(1.0, text="Auto-fix complete!")
        st.rerun()

    # Show auto-fix results
    if st.session_state.auto_fix_progress:
        st.divider()
        for entry in st.session_state.auto_fix_progress:
            icon = {"applied": "✅", "tests_failed": "❌", "failed": "❌",
                    "merge_failed": "⚠️", "error": "💥", "quota_exhausted": "🚫"}.get(entry["status"], "⚪")
            st.caption(f"{icon} {entry['label']} — {entry['status']}")

    st.divider()

    # Log
    if st.session_state.log:
        st.subheader("Activity Log")
        for entry in reversed(st.session_state.log[-10:]):
            st.caption(entry)


# ── Main area ─────────────────────────────────────────────────────────────────

tab_scan, tab_plan, tab_fix, tab_history, tab_stats = st.tabs([
    "🔍 Scan Results",
    "🗺️ Fix Plan",
    "🔧 Fix Console",
    "📋 History",
    "📊 Stats",
])


# ── Tab 1: Scan Results ───────────────────────────────────────────────────────

with tab_scan:
    st.header("Scan Results")

    if not st.session_state.scan_results:
        st.info("No scan results yet. Run a scan or load a previous one from the sidebar.")
    else:
        results = st.session_state.scan_results
        issues = results.get("issues", [])

        # Summary row
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Total Issues", results.get("total_issues", 0))
        col2.metric("High", sum(1 for i in issues if i.get("severity") == "high"))
        col3.metric("Medium", sum(1 for i in issues if i.get("severity") == "medium"))
        col4.metric("Low", sum(1 for i in issues if i.get("severity") == "low"))

        st.caption(f"Scan ID: {results.get('scan_id')} | "
                   f"Started: {results.get('started_at')} | "
                   f"Finished: {results.get('finished_at')}")

        st.divider()

        # Filters
        col1, col2, col3 = st.columns(3)
        with col1:
            filter_severity = st.multiselect(
                "Severity", ["high", "medium", "low"],
                default=["high", "medium", "low"]
            )
        with col2:
            filter_type = st.multiselect(
                "Issue Type",
                list(set(i.get("issue_type", "") for i in issues)),
                default=list(set(i.get("issue_type", "") for i in issues))
            )
        with col3:
            filter_file = st.text_input("Filter by file", placeholder="e.g. scanner")

        # Filter issues
        filtered = [
            i for i in issues
            if i.get("severity") in filter_severity
            and i.get("issue_type") in filter_type
            and (not filter_file or filter_file.lower() in i.get("file", "").lower())
        ]

        st.caption(f"Showing {len(filtered)} of {len(issues)} issues")

        # Issue list
        for i, issue in enumerate(filtered):
            with st.expander(
                f"{severity_badge(issue.get('severity', 'low'))} "
                f"[{issue.get('issue_type', '').upper()}] "
                f"{issue.get('file', '')}:{issue.get('line', '')} — "
                f"{issue.get('description', '')[:60]}"
            ):
                col1, col2 = st.columns([3, 1])
                with col1:
                    st.write(f"**File:** `{issue.get('file')}`")
                    st.write(f"**Line:** {issue.get('line')}")
                    st.write(f"**Type:** {issue.get('issue_type')}")
                    st.write(f"**Severity:** {issue.get('severity')}")
                    st.write(f"**Description:** {issue.get('description')}")
                    if issue.get("extra"):
                        st.write(f"**Extra:** {issue.get('extra')}")
                with col2:
                    if st.button("Fix this →", key=f"fix_{issue.get('file')}_{issue.get('line')}_{i}",
                                  disabled=st.session_state.agent is None):
                        st.session_state.active_fix = issue
                        log(f"Fix queued: {issue.get('file')}:{issue.get('line')}")
                        st.rerun()


# ── Tab 2: Fix Plan ───────────────────────────────────────────────────────────

with tab_plan:
    st.header("Fix Plan")

    plan = st.session_state.plan
    if not plan:
        # Try loading from disk
        if st.session_state.repo_path:
            plan_data = load_last_plan(st.session_state.repo_path)
            if plan_data:
                st.info("Showing last saved plan.")
                items = plan_data.get("items", [])

                st.write(f"**Summary:** {plan_data.get('summary', '')}")
                col1, col2, col3 = st.columns(3)
                col1.metric("Actionable", plan_data.get("actionable", 0))
                col2.metric("Skipped", plan_data.get("skipped", 0))
                col3.metric("Total", plan_data.get("total_issues", 0))

                st.divider()
                for i, item in enumerate([x for x in items if not x.get("skipped")], 1):
                    with st.expander(
                        f"#{i} [{item.get('priority_score')}] "
                        f"{severity_badge(item.get('severity', 'low'))} "
                        f"{item.get('file')}:{item.get('line')} — "
                        f"{item.get('description', '')[:50]}"
                    ):
                        st.write(f"**Strategy:** {item.get('fix_strategy')}")
                        st.write(f"**Risk:** {item.get('risk_level')} "
                                 f"(impact={item.get('impact_radius')})")
                        if st.button("Fix this →",
                                     key=f"plan_fix_{item.get('file')}_{item.get('line')}_{i}",
                                     disabled=st.session_state.agent is None):
                            st.session_state.active_fix = item
                            st.rerun()
            else:
                st.info("No plan yet. Generate a plan from the sidebar.")
        else:
            st.info("Connect to a repository first.")
    else:
        st.write(f"**Summary:** {plan.summary}")
        col1, col2, col3 = st.columns(3)
        col1.metric("Actionable", len(plan.actionable()))
        col2.metric("Skipped", len(plan.skipped))
        col3.metric("Total", plan.total_issues)

        st.divider()
        st.subheader("Actionable Items")
        for i, item in enumerate(plan.actionable(), 1):
            with st.expander(
                f"#{i} [Score: {item.priority_score}] "
                f"{severity_badge(item.severity)} "
                f"{item.file}:{item.line} — {item.description[:50]}"
            ):
                st.write(f"**Strategy:** {item.fix_strategy}")
                st.write(f"**Risk:** {item.risk_level} (impact={item.impact_radius})")
                if st.button("Fix this →",
                             key=f"planobj_fix_{item.file}_{item.line}_{i}",
                             disabled=st.session_state.agent is None):
                    st.session_state.active_fix = item if isinstance(item, dict) else item.__dict__
                    st.rerun()

        if plan.skipped:
            st.divider()
            st.subheader("Skipped (previously rejected)")
            for item in plan.skipped:
                st.caption(f"⏭️ {item.file}:{item.line} — {item.skip_reason}")


# ── Tab 3: Fix Console ────────────────────────────────────────────────────────

with tab_fix:
    st.header("Fix Console")

    active = st.session_state.active_fix
    if not active:
        st.info("Select an issue to fix from the Scan Results or Fix Plan tab.")
    else:
        issue = active if isinstance(active, dict) else active.__dict__

        st.subheader("Selected Issue")
        col1, col2 = st.columns([3, 1])
        with col1:
            st.write(f"**File:** `{issue.get('file')}`")
            st.write(f"**Line:** {issue.get('line')}")
            st.write(f"**Description:** {issue.get('description')}")
        with col2:
            if st.button("❌ Clear", use_container_width=True):
                st.session_state.active_fix = None
                st.rerun()

        st.divider()

        # ── Confirmation 1: Approve fix generation ────────────────
        st.subheader("Step 1 — Approve Fix Generation")
        st.warning("⚠️ The agent will generate a fix for this issue. "
                   "No code will be changed yet.")

        if st.button("✅ Generate Fix", use_container_width=True,
                      disabled=st.session_state.agent is None,
                      type="primary"):
            with st.spinner("Running Coder → Reviewer loop... this may take a minute."):
                try:
                    scan_id = (st.session_state.scan_results or {}).get("scan_id", "manual")
                    fix_result = st.session_state.agent.fix_issue(issue, scan_id)
                    st.session_state.fix_result = fix_result
                    log(f"Fix generated: {fix_result.get('status')} for {issue.get('file')}")
                except Exception as e:
                    st.error(f"Fix generation failed: {e}")

        # ── Show fix result ───────────────────────────────────────
        if hasattr(st.session_state, "fix_result") and st.session_state.fix_result:
            fix = st.session_state.fix_result
            status = fix.get("status", "failed")

            st.divider()
            st.subheader("Step 2 — Review Fix")

            if status == "failed":
                st.error(f"Fix failed: {fix.get('error')}")

            elif status == "tests_failed":
                st.error(f"Tests failed after self-healing: {fix.get('error', '')[:200]}")
                st.write(f"**Branch:** `{fix.get('fix_branch')}`")

            elif status == "ready_for_approval":
                st.success("✅ Fix generated and tests passed!")
                st.write(f"**Branch:** `{fix.get('fix_branch')}`")
                st.write(f"**Explanation:** {fix.get('explanation')}")

                # Show diff
                if fix.get("diff"):
                    st.subheader("Diff")
                    st.code(fix.get("diff"), language="diff")

                # Show test result
                test_res = fix.get("test_result", {})
                if test_res:
                    st.subheader("Test Results")
                    if test_res.get("passed"):
                        st.success(f"✅ {test_res.get('summary', 'Tests passed')}")
                    else:
                        st.error(f"❌ {test_res.get('summary', 'Tests failed')}")

                st.divider()

                # ── Confirmation 2: Approve the fix ──────────────
                st.subheader("Step 3 — Apply Fix to Codebase")
                st.warning("⚠️ This will merge the fix branch into master. Cannot be undone.")

                col1, col2 = st.columns(2)
                with col1:
                    if st.button("✅ Apply Fix", use_container_width=True, type="primary"):
                        with st.spinner("Merging..."):
                            success = st.session_state.agent.apply_fix(
                                fix_branch=fix.get("fix_branch"),
                                fix_id=fix.get("fix_id", 0),
                                issue_id=issue.get("id", 0),
                            )
                            if success:
                                st.success("✅ Fix applied and merged to master!")
                                st.session_state.fix_result = None
                                st.session_state.active_fix = None
                                log(f"Fix applied: {issue.get('file')}")
                                st.session_state.fix_history.append({
                                    "file": issue.get("file"),
                                    "description": issue.get("description"),
                                    "status": "applied",
                                    "time": datetime.now().strftime("%H:%M:%S"),
                                })
                                st.rerun()
                            else:
                                st.error("Merge failed.")

                with col2:
                    reject_reason = st.text_input("Rejection reason (optional)")
                    if st.button("❌ Reject Fix", use_container_width=True):
                        st.session_state.agent.reject_fix(
                            issue=issue,
                            fix_branch=fix.get("fix_branch"),
                            fix_id=fix.get("fix_id", 0),
                            reason=reject_reason,
                        )
                        st.warning("Fix rejected and logged to memory.")
                        st.session_state.fix_result = None
                        st.session_state.active_fix = None
                        log(f"Fix rejected: {issue.get('file')} — {reject_reason}")
                        st.session_state.fix_history.append({
                            "file": issue.get("file"),
                            "description": issue.get("description"),
                            "status": "rejected",
                            "time": datetime.now().strftime("%H:%M:%S"),
                        })
                        st.rerun()


# ── Tab 4: History ────────────────────────────────────────────────────────────

with tab_history:
    st.header("Fix History")

    if st.session_state.agent:
        from memory.sqlite import SQLiteMemory
        mem = SQLiteMemory()
        stats = mem.get_stats()
        rejections = mem.get_rejections()

        col1, col2, col3 = st.columns(3)
        col1.metric("Total Fixed", stats.get("fixed", 0))
        col2.metric("Total Rejected", stats.get("rejected", 0))
        col3.metric("Total Scans", stats.get("total_scans", 0))

        if rejections:
            st.divider()
            st.subheader("Rejection Memory")
            st.caption("These issue types will be skipped in future plans.")
            for r in rejections:
                st.write(f"- `{r.get('file')}` — {r.get('issue_type')}: "
                         f"{r.get('description', '')[:60]} "
                         f"*(reason: {r.get('reason', 'none')})*")

    if st.session_state.fix_history:
        st.divider()
        st.subheader("This Session")
        for entry in reversed(st.session_state.fix_history):
            icon = "✅" if entry["status"] == "applied" else "❌"
            st.write(f"{icon} `{entry['file']}` — {entry['description'][:50]} "
                     f"at {entry['time']}")
    else:
        if not st.session_state.agent:
            st.info("Connect to a repository to view history.")
        else:
            st.info("No fixes applied this session yet.")


# ── Tab 5: Stats ──────────────────────────────────────────────────────────────

with tab_stats:
    st.header("Stats")

    if st.session_state.agent:
        stats = st.session_state.agent.stats()

        col1, col2 = st.columns(2)
        with col1:
            st.metric("Total Scans", stats.get("total_scans", 0))
            st.metric("Total Issues Found", stats.get("total_issues", 0))
            st.metric("Open Issues", stats.get("open", 0))
        with col2:
            st.metric("Fixed", stats.get("fixed", 0))
            st.metric("Rejected", stats.get("rejected", 0))
            st.metric("Failed", stats.get("failed", 0))

        if st.session_state.scan_results:
            results = st.session_state.scan_results
            issues = results.get("issues", [])
            if issues:
                st.divider()
                st.subheader("Issue Breakdown")

                type_counts = {}
                for i in issues:
                    t = i.get("issue_type", "unknown")
                    type_counts[t] = type_counts.get(t, 0) + 1

                for t, count in sorted(type_counts.items(), key=lambda x: -x[1]):
                    st.progress(count / len(issues), text=f"{t}: {count}")

    else:
        st.info("Connect to a repository to view stats.")
