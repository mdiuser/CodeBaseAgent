# Codebase Self-Evolving Agent

An autonomous multi-agent AI system that continuously scans, plans, and applies code quality improvements to software projects — without requiring manual developer initiation.

> **Academic Project** — MCAP21 Mini Project 1B, Semester 2 | MET Institute of Computer Science, 2025-2026

---

## How It Works

```
SCAN → PLAN → FIX (Coder ⟷ Reviewer loop) → PATCH → TEST → APPROVE/REJECT
```

1. **Scanner** — detects complexity, dead code, long functions, deep nesting (Python, JS, TS, Go, Rust)
2. **Planner** — scores issues by severity × impact radius, skips previously rejected ones
3. **Coder** — generates fixes using Gemini Pro with RAG context from your codebase
4. **Reviewer** — independent review via Groq Llama 3.3; loops with Coder up to 3 times
5. **Executor** — runs pytest with self-healing (re-invokes Coder if tests fail, up to 3 attempts)
6. **Git Manager** — every fix lives on its own branch; merged on approval, deleted on rejection, pushed to remote automatically

---

## Setup

### 1. Clone and create a virtual environment

```bash
git clone https://github.com/your-username/codebase-agent.git
cd codebase-agent
python3.12 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Add API keys

Create a `.env` file in the project root:

```
GEMINI_API_KEY=your_gemini_api_key_here
GROQ_API_KEY=your_groq_api_key_here
```

- Gemini API key: [aistudio.google.com](https://aistudio.google.com) (free tier)
- Groq API key: [console.groq.com](https://console.groq.com) (free tier)

### 3. Launch the UI

```bash
streamlit run ui/app.py
```

Then open [http://localhost:8501](http://localhost:8501) in your browser.

---

## Using the UI

1. **Connect** — enter the path to any Python/JS/TS/Go/Rust repo and click Connect
2. **Run Scan** — detects issues in changed files (or full scan)
3. **Generate Plan** — prioritized list of fixes with strategies
4. **Fix** — click "Fix this →" on any issue; the agent runs the full Coder→Reviewer→Test loop
5. **Review diff** — see exactly what changed before committing
6. **Approve or Reject** — approve merges to master and pushes to GitHub; reject logs to memory so it's never suggested again

---

## CLI Usage

```bash
# Scan only
python main.py /path/to/repo --scan

# Scan and generate plan
python main.py /path/to/repo --scan --plan

# Full scan (all files, not just changed)
python main.py /path/to/repo --scan --full --plan

# Show stats
python main.py /path/to/repo --stats
```

---

## Architecture

```
codebase-agent/
├── agents/
│   ├── scanner.py       # Static analysis (radon, vulture, tree-sitter)
│   ├── planner.py       # Issue prioritization (Gemini Flash)
│   ├── coder.py         # Fix generation (Gemini Pro)
│   ├── reviewer.py      # Independent review (Groq Llama 3.3)
│   └── test_writer.py   # Auto pytest generation (Gemini Flash)
├── core/
│   ├── git_manager.py   # Branch, snapshot, rollback, merge, push
│   ├── executor.py      # pytest runner with self-healing
│   ├── patcher.py       # AST-level patching via libcst
│   ├── graph.py         # Dependency graph + impact radius (networkx)
│   └── terminal.py      # Whitelisted subprocess execution
├── memory/
│   ├── sqlite.py        # Issue/fix/rejection history
│   └── chroma.py        # Vector RAG (sentence-transformers + ChromaDB)
├── scheduler/
│   └── jobs.py          # APScheduler for timed scans
├── ui/
│   └── app.py           # Streamlit dashboard
├── main.py              # Central CodebaseAgent orchestrator
└── config.py            # API keys and thresholds
```

---

## GitHub Actions

On every pull request touching source files, the workflow in `.github/workflows/pr-review.yml` automatically:
- Runs the scanner on changed files
- Posts inline warnings on high-severity issues
- Writes a scan summary table to the PR check page
- Uploads `data/pr_scan.json` as a downloadable artifact

Add `GEMINI_API_KEY` and `GROQ_API_KEY` to your repo's **Settings → Secrets → Actions** to enable it.

---

## Tech Stack

| Category | Technology |
|---|---|
| LLM (generation & planning) | Google Gemini 2.5 Flash / Pro |
| LLM (review) | Groq Llama-3.3-70b-versatile |
| Code analysis | radon, vulture, tree-sitter, libcst |
| Vector RAG | ChromaDB + sentence-transformers |
| Dependency graph | networkx |
| Persistence | SQLite |
| Git | GitPython |
| Scheduler | APScheduler |
| UI | Streamlit |
| Runtime | Python 3.12 |
