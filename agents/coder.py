import re
import sys
import time


class QuotaExhaustedException(Exception):
    """Raised when both Gemini and Groq quotas are exhausted."""
    pass
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from google import genai
from google.genai import types
from groq import Groq

sys.path.insert(0, str(Path(__file__).parent.parent))
import config


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class CoderResult:
    success: bool
    file: str
    function_name: Optional[str]
    original_code: str
    generated_code: str
    explanation: str
    error: str = ""

    def to_dict(self):
        return {
            "success": self.success,
            "file": self.file,
            "function_name": self.function_name,
            "original_code": self.original_code,
            "generated_code": self.generated_code,
            "explanation": self.explanation,
            "error": self.error,
        }


# ── CoderAgent ────────────────────────────────────────────────────────────────

class CoderAgent:
    def __init__(self):
        self.client = genai.Client(api_key=config.GEMINI_API_KEY)
        self.groq = Groq(api_key=config.GROQ_API_KEY)

    # ── Read file context ─────────────────────────────────────────────────────

    def _read_file(self, repo_path: str, filepath: str) -> str:
        path = Path(repo_path) / filepath
        if path.exists():
            return path.read_text(encoding="utf-8", errors="ignore")
        return ""

    # ── Build prompt ──────────────────────────────────────────────────────────

    def _build_prompt(
        self,
        issue: dict,
        file_content: str,
        rag_context: list[dict],
        reviewer_feedback: Optional[str] = None,
        previous_attempt: Optional[str] = None,
    ) -> str:

        context_text = ""
        if rag_context:
            context_text = "\n\nRelated code from codebase:\n"
            for hit in rag_context[:4]:
                context_text += (
                    f"\n--- {hit['metadata']['file']}:"
                    f"{hit['metadata']['start_line']}-"
                    f"{hit['metadata']['end_line']} ---\n"
                    f"{hit['text'][:400]}\n"
                )

        feedback_text = ""
        if reviewer_feedback and previous_attempt:
            feedback_text = f"""
Previous fix attempt:
```python
{previous_attempt}
```

Reviewer feedback (you MUST address this):
{reviewer_feedback}
"""

        prompt = f"""You are an expert Python engineer. Fix the following code issue.

Issue:
- File: {issue.get('file')}
- Line: {issue.get('line')}
- Type: {issue.get('issue_type')}
- Severity: {issue.get('severity')}
- Description: {issue.get('description')}
- Fix strategy: {issue.get('fix_strategy', 'Refactor to improve quality.')}

Current file content:
```python
{file_content}
```
{context_text}
{feedback_text}

Instructions:
1. Fix ONLY the specific issue described. Do not change unrelated code.
2. Preserve all existing functionality exactly.
3. Keep the same function signatures unless the issue requires changing them.
4. Add a brief docstring if the function lacks one.
5. Return the COMPLETE fixed file content, not just the changed function.

Respond using EXACTLY this format and nothing else:

FUNCTION: <name of the primary function changed, or null>
EXPLANATION: <one sentence explaining what was changed and why>
CODE:
```python
<complete fixed file content here>
```"""

        return prompt

    # ── LLM call with Groq fallback ───────────────────────────────────────────

    def _call_llm(self, prompt: str) -> str:
        """Call Gemini. On repeated 429s fall back to Groq automatically."""
        try:
            response = self.client.models.generate_content(
                model=config.GEMINI_PRO,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    max_output_tokens=8000,
                )
            )
            return response.text.strip()
        except Exception as e:
            err = str(e)
            if "429" not in err and "RESOURCE_EXHAUSTED" not in err:
                raise

        # Gemini rate limited — fall back to Groq immediately
        print("[Coder] Gemini rate limited. Falling back to Groq...")
        try:
            response = self.groq.chat.completions.create(
                model=config.GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=8000,
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if "429" in str(e) or "rate_limit" in str(e).lower() or "quota" in str(e).lower():
                raise QuotaExhaustedException("Both Gemini and Groq quotas exhausted.")
            raise

    # ── Generate fix ──────────────────────────────────────────────────────────

    def generate_fix(
        self,
        repo_path: str,
        issue: dict,
        rag_context: Optional[list[dict]] = None,
        reviewer_feedback: Optional[str] = None,
        previous_attempt: Optional[str] = None,
    ) -> CoderResult:
        """
        Generate a fix for a single issue using Gemini Pro.
        If reviewer_feedback is provided, this is a revision attempt.
        """
        rag_context = rag_context or []
        filepath = issue.get("file", "")
        file_content = self._read_file(repo_path, filepath)

        if not file_content:
            return CoderResult(
                success=False,
                file=filepath,
                function_name=None,
                original_code="",
                generated_code="",
                explanation="",
                error=f"File not found or empty: {filepath}",
            )

        prompt = self._build_prompt(
            issue=issue,
            file_content=file_content,
            rag_context=rag_context,
            reviewer_feedback=reviewer_feedback,
            previous_attempt=previous_attempt,
        )

        attempt_type = "revision" if reviewer_feedback else "initial fix"
        print(f"[Coder] Generating {attempt_type} for {filepath}:{issue.get('line')} "
              f"({issue.get('issue_type')})")

        try:
            raw = self._call_llm(prompt)

            # Parse structured format: FUNCTION / EXPLANATION / CODE block
            function_name = None
            explanation = ""
            fixed_code = ""

            fn_match = re.search(r"^FUNCTION:\s*(.+)$", raw, re.MULTILINE)
            if fn_match:
                val = fn_match.group(1).strip()
                function_name = None if val.lower() == "null" else val

            exp_match = re.search(r"^EXPLANATION:\s*(.+)$", raw, re.MULTILINE)
            if exp_match:
                explanation = exp_match.group(1).strip()

            code_match = re.search(r"CODE:\s*```(?:python)?\s*\n(.*?)```", raw, re.DOTALL)
            if code_match:
                fixed_code = code_match.group(1).strip()

            # Fallback: bare code block anywhere in response
            if not fixed_code:
                fallback = re.search(r"```(?:python)?\s*\n(.*?)```", raw, re.DOTALL)
                if fallback:
                    fixed_code = fallback.group(1).strip()

            if not fixed_code:
                return CoderResult(
                    success=False,
                    file=filepath,
                    function_name=None,
                    original_code=file_content,
                    generated_code="",
                    explanation="",
                    error="LLM returned no code block in response.",
                )

            print(f"[Coder] Fix generated. Function: {function_name}. {explanation}")

            return CoderResult(
                success=True,
                file=filepath,
                function_name=function_name,
                original_code=file_content,
                generated_code=fixed_code,
                explanation=explanation,
            )

        except QuotaExhaustedException:
            raise  # let it propagate up to stop the auto-fix loop
        except Exception as e:
            print(f"[Coder] Error: {e}")
            return CoderResult(
                success=False,
                file=filepath,
                function_name=None,
                original_code=file_content,
                generated_code="",
                explanation="",
                error=str(e),
            )


# ── CLI test (requires API key) ───────────────────────────────────────────────

if __name__ == "__main__":
    repo = sys.argv[1] if len(sys.argv) > 1 else "."

    mock_issue = {
        "file": "agents/scanner.py",
        "line": 1,
        "issue_type": "dead_code",
        "severity": "low",
        "description": "Unused import: 'os'",
        "language": "python",
        "fix_strategy": "Remove the unused import statement.",
        "extra": {},
    }

    coder = CoderAgent()
    result = coder.generate_fix(repo_path=repo, issue=mock_issue)

    print("\n── Coder Result ──────────────────────────────────────────")
    print(f"Success     : {result.success}")
    print(f"Function    : {result.function_name}")
    print(f"Explanation : {result.explanation}")
    if result.error:
        print(f"Error       : {result.error}")
    if result.generated_code:
        print(f"Generated   :\n{result.generated_code[:300]}...")
