import json
import re
import sys
import time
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
class TestWriterResult:
    success: bool
    source_file: str
    test_file: str
    test_code: str
    functions_covered: list[str]
    error: str = ""

    def to_dict(self):
        return {
            "success": self.success,
            "source_file": self.source_file,
            "test_file": self.test_file,
            "test_code": self.test_code,
            "functions_covered": self.functions_covered,
            "error": self.error,
        }


# ── TestWriterAgent ───────────────────────────────────────────────────────────

class TestWriterAgent:
    def __init__(self):
        self.client = genai.Client(api_key=config.GEMINI_API_KEY)
        self.groq = Groq(api_key=config.GROQ_API_KEY)

    def _call_llm(self, prompt: str) -> str:
        """Call Gemini Flash. On repeated 429s fall back to Groq."""
        try:
            response = self.client.models.generate_content(
                model=config.GEMINI_FLASH,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    max_output_tokens=3000,
                )
            )
            return response.text.strip()
        except Exception as e:
            err = str(e)
            if "429" not in err and "RESOURCE_EXHAUSTED" not in err:
                raise

        print("[TestWriter] Gemini rate limited. Falling back to Groq...")
        response = self.groq.chat.completions.create(
            model=config.GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=3000,
        )
        return response.choices[0].message.content.strip()

    def _get_test_file_path(self, source_file: str, repo_path: str) -> str:
        """Derive test file path from source file path."""
        source = Path(source_file)
        # agents/scanner.py -> tests/test_scanner.py
        test_name = f"test_{source.stem}.py"
        test_path = Path(repo_path) / "tests" / test_name
        return str(test_path)

    def _read_file(self, repo_path: str, filepath: str) -> str:
        path = Path(repo_path) / filepath
        if path.exists():
            return path.read_text(encoding="utf-8", errors="ignore")
        return ""

    def _build_prompt(
        self,
        source_file: str,
        file_content: str,
        function_names: list[str],
        existing_tests: str = "",
    ) -> str:

        functions_text = ", ".join(function_names) if function_names else "all functions"
        existing_text = ""
        if existing_tests:
            existing_text = f"\nExisting tests (do not duplicate):\n```python\n{existing_tests[:1000]}\n```\n"

        return f"""You are an expert Python engineer writing pytest tests.

Source file: {source_file}
Functions to test: {functions_text}

Source code:
```python
{file_content[:3000]}
```
{existing_text}

Write comprehensive pytest tests for the specified functions.

Rules:
1. Use pytest style (no unittest classes unless needed)
2. Test normal cases, edge cases, and error cases
3. Use descriptive test function names: test_<function>_<scenario>
4. Mock external dependencies (API calls, file I/O, DB) with pytest-mock or unittest.mock
5. Keep tests focused and independent
6. Do NOT test private methods (starting with _) unless critical
7. Import the module correctly based on the file path

Respond with JSON only:
{{
  "test_code": "complete pytest test file content",
  "functions_covered": ["list", "of", "function", "names", "tested"]
}}

JSON only. No markdown. No extra text."""

    def write_tests(
        self,
        repo_path: str,
        source_file: str,
        function_names: Optional[list[str]] = None,
        write_to_disk: bool = True,
    ) -> TestWriterResult:
        """
        Generate pytest tests for a source file.
        Writes to tests/test_<filename>.py by default.
        """
        function_names = function_names or []
        file_content = self._read_file(repo_path, source_file)

        if not file_content:
            return TestWriterResult(
                success=False,
                source_file=source_file,
                test_file="",
                test_code="",
                functions_covered=[],
                error=f"Source file not found: {source_file}",
            )

        test_file_path = self._get_test_file_path(source_file, repo_path)

        # Read existing tests if any
        existing_tests = ""
        if Path(test_file_path).exists():
            existing_tests = Path(test_file_path).read_text(encoding="utf-8", errors="ignore")

        print(f"[TestWriter] Writing tests for {source_file} → {Path(test_file_path).name}")

        prompt = self._build_prompt(
            source_file=source_file,
            file_content=file_content,
            function_names=function_names,
            existing_tests=existing_tests,
        )

        try:
            raw = self._call_llm(prompt)

            # Strip markdown if present
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            raw = raw.strip()

            data = json.loads(raw)
            test_code = data.get("test_code", "").strip()
            functions_covered = data.get("functions_covered", [])

            if not test_code:
                return TestWriterResult(
                    success=False,
                    source_file=source_file,
                    test_file=test_file_path,
                    test_code="",
                    functions_covered=[],
                    error="LLM returned empty test_code",
                )

            # Write to disk
            if write_to_disk:
                Path(test_file_path).parent.mkdir(parents=True, exist_ok=True)
                Path(test_file_path).write_text(test_code, encoding="utf-8")
                print(f"[TestWriter] Written to {test_file_path}")

            print(f"[TestWriter] Covered: {functions_covered}")

            return TestWriterResult(
                success=True,
                source_file=source_file,
                test_file=test_file_path,
                test_code=test_code,
                functions_covered=functions_covered,
            )

        except json.JSONDecodeError as e:
            import re
            match = re.search(r"```(?:python)?\s*\n(.*?)```", raw, re.DOTALL)
            if match:
                test_code = match.group(1).strip()
                if write_to_disk:
                    Path(test_file_path).parent.mkdir(parents=True, exist_ok=True)
                    Path(test_file_path).write_text(test_code, encoding="utf-8")
                return TestWriterResult(
                    success=True,
                    source_file=source_file,
                    test_file=test_file_path,
                    test_code=test_code,
                    functions_covered=[],
                )
            return TestWriterResult(
                success=False,
                source_file=source_file,
                test_file=test_file_path,
                test_code="",
                functions_covered=[],
                error=f"JSON parse failed: {e}",
            )

        except Exception as e:
            print(f"[TestWriter] Error: {e}")
            return TestWriterResult(
                success=False,
                source_file=source_file,
                test_file=test_file_path,
                test_code="",
                functions_covered=[],
                error=str(e),
            )


# ── CLI test (requires API key) ───────────────────────────────────────────────

if __name__ == "__main__":
    repo = sys.argv[1] if len(sys.argv) > 1 else "."

    writer = TestWriterAgent()
    result = writer.write_tests(
        repo_path=repo,
        source_file="core/graph.py",
        function_names=["build", "get_impact_radius"],
        write_to_disk=False,
    )

    print("\n── TestWriter Result ─────────────────────────────────────")
    print(f"Success   : {result.success}")
    print(f"Test file : {result.test_file}")
    print(f"Covered   : {result.functions_covered}")
    if result.error:
        print(f"Error     : {result.error}")
    if result.test_code:
        print(f"\nGenerated tests:\n{result.test_code[:500]}...")
