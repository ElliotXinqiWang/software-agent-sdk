"""Implementation of test generator tool executor."""

import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from openhands.sdk.conversation.impl.local_conversation import LocalConversation
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.llm import TextContent
from openhands.sdk.logger import get_logger
from openhands.sdk.tool.tool import ToolExecutor
from openhands.tools.test_generator.definition import TestGeneratorObservation

if TYPE_CHECKING:
    from openhands.tools.test_generator.definition import TestGeneratorAction

logger = get_logger(__name__)


class TestGeneratorExecutor(ToolExecutor):
    """Executor for test generator operations."""

    def __init__(self, workspace: str):
        self._workspace = Path(workspace)
        self._generator_dir = self._workspace / ".test_generator"

    def __call__(  # type: ignore[override]
        self,
        action: "TestGeneratorAction",
        conversation: LocalConversation | None = None,
    ) -> TestGeneratorObservation:
        """Execute a test generator action."""
        if action.command == "generate":
            if conversation is None:
                return TestGeneratorObservation.from_text(
                    text="conversation is required for 'generate' command",
                    command="generate",
                    is_error=True,
                )
            return self._generate_tests(action, conversation)
        elif action.command == "run":
            return self._run_tests(action)
        else:
            return TestGeneratorObservation.from_text(
                text=f"Unsupported command: {action.command}",
                command=action.command,
                is_error=True,
            )

    def _generate_tests(
        self,
        action: "TestGeneratorAction",
        conversation: LocalConversation,
    ) -> TestGeneratorObservation:
        """Generate test scripts using a subagent."""
        if not action.issue_text:
            return TestGeneratorObservation.from_text(
                text="issue_text is required for 'generate' command",
                command="generate",
                is_error=True,
            )

        try:
            from openhands.tools.preset.default import get_default_agent

            parent_llm = conversation.agent.llm
            generator_agent = get_default_agent(parent_llm, cli_mode=True)

            generator_conversation = LocalConversation(
                agent=generator_agent,
                workspace=str(self._workspace),
            )

            # Build context sections
            repo_path = action.repo_path or str(self._workspace)

            setup_section = ""
            if action.setup_commands:
                setup_section = (
                    "\n<environment_setup>\n"
                    "Use these commands to set up the environment before "
                    "running any code:\n"
                    + "\n".join(f"  {cmd}" for cmd in action.setup_commands)
                    + "\n</environment_setup>\n"
                )

            framework_section = ""
            if action.test_framework:
                framework_section = (
                    f"\n<test_framework>{action.test_framework}"
                    f"</test_framework>\n"
                )

            modified_section = ""
            if action.modified_files:
                modified_section = (
                    "\n<modified_files>\n"
                    + "\n".join(f"  - {f}" for f in action.modified_files)
                    + "\n</modified_files>\n"
                )

            generation_prompt = f"""You are a senior test engineer. Your job is to write tests that catch INCOMPLETE fixes — where the developer fixed the surface symptom but missed deeper problems.

Analysis of 39 real-world failures shows these patterns your tests MUST catch:
- B1 (51%): Developer only fixed one component/path but missed parallel ones (e.g., fixed write but not read)
- B2 (15%): Fix broke existing functionality (regressions)
- B3 (21%): Fix was in the right place but had subtle logic errors (wrong values, operator precedence, off-by-one)

<issue_description>
{action.issue_text}
</issue_description>

<repository_path>{repo_path}</repository_path>
{setup_section}{framework_section}{modified_section}

=== PHASE 1: EXPLORE (use tools) ===

1. Set up environment (run setup commands if provided).

2. Find and READ existing tests for this feature:
   - `grep -rn "def test_" tests/ | grep -i "<keyword>"` to find relevant test files
   - READ at least 2 existing test functions — note their assertion style, fixtures, and inputs
   - Your tests MUST match the depth and style of these existing tests

3. Read the source code being fixed:
   - Identify the FULL call chain
   - Identify ALL parallel components (e.g., if fixing a Writer class, find the corresponding Reader class)
   - If the issue mentions a method, find ALL callers and callees

=== PHASE 2: DESIGN TESTS ===

**F2P tests** — Must catch incomplete fixes. Apply ALL relevant rules:

RULE 1 — ASSERT CORRECT OUTPUT VALUES, NOT JUST "NO ERROR":
  BAD:  `result = func(input)`  (only checks no crash)
  GOOD: `assert result == expected_value`
  GOOD: `assert_identical(result, expected)`
  Use the SAME assertion helpers as existing tests (assert_equal, assert_identical, assertEqual, etc.)

RULE 2 — PAIRED OPERATIONS (catches B1 "missed component"):
  If issue touches write → test read too (round-trip: write → read → compare)
  If issue touches format → test parse too
  If issue touches set_X → test get_X / reset_X too
  If issue touches __init__ accepting new params → test ALL methods that use those params
  If issue adds a feature to class A → check if sibling classes B, C also need it

RULE 3 — REGRESSION GUARD (catches B2 "broke existing"):
  For EACH function you think will be modified, write a P2P test covering its EXISTING behavior.
  Use inputs from existing tests — do NOT invent synthetic ones.
  If the fix changes a regex/validator, test inputs that SHOULD still be accepted AND inputs that SHOULD still be rejected.

RULE 4 — LOGIC PRECISION (catches B3 "subtle errors"):
  If issue involves negative numbers → test sign propagation across ALL components
  If issue involves operator expressions → test with overlapping/non-empty sets
  If issue involves string formatting → test exact string match including error messages
  If issue involves numerical computation → compare against a reference (numpy, manual calc)
  If issue involves timedelta/datetime → test zero, negative, boundary values

RULE 5 — USE REAL INPUTS:
  - Use the EXACT examples from the issue MVCE
  - Use inputs from existing tests for the same feature
  - Do NOT invent formats/patterns not used in real code

=== PHASE 3: WRITE THE SCRIPT ===

Name F2P tests `test_f2p_*`, P2P tests `test_p2p_*`.

Aim for 2-4 F2P tests and 3-5 P2P tests.
Use the same import patterns and assertion helpers as existing tests.
Do NOT include `if __name__ == "__main__"` blocks.

=== PHASE 4: OUTPUT ===

===TEST_SCRIPT_START===
<complete Python test file>
===TEST_SCRIPT_END===

===TEST_METADATA_START===
{{
  "fail_to_pass_tests": ["test_f2p_...", ...],
  "pass_to_pass_tests": ["test_p2p_...", ...],
  "test_framework": "pytest"
}}
===TEST_METADATA_END===
"""

            generator_conversation.send_message(generation_prompt)
            generator_conversation.run()

            final_response = get_agent_final_response(
                generator_conversation.state.events
            )

            if not final_response:
                return TestGeneratorObservation.from_text(
                    text="Failed to get response from generator subagent",
                    command="generate",
                    is_error=True,
                )

            return self._parse_and_save_generated_tests(final_response)

        except Exception as e:
            logger.error(f"Failed to generate tests: {e}", exc_info=True)
            return TestGeneratorObservation.from_text(
                text=f"Failed to generate tests: {str(e)}",
                command="generate",
                is_error=True,
            )

    def _parse_and_save_generated_tests(
        self, response: str
    ) -> TestGeneratorObservation:
        """Parse subagent response, extract test script and metadata, save."""

        # Extract test script content
        script_match = re.search(
            r"===TEST_SCRIPT_START===\s*\n(.*?)\n\s*===TEST_SCRIPT_END===",
            response,
            re.DOTALL,
        )
        if script_match:
            script_content = script_match.group(1).strip()
        else:
            # Fallback: try to extract a Python code block
            code_match = re.search(
                r"```python\s*\n(.*?)```", response, re.DOTALL
            )
            if code_match:
                script_content = code_match.group(1).strip()
                logger.warning(
                    "Used fallback code block extraction for test script"
                )
            else:
                return TestGeneratorObservation.from_text(
                    text=(
                        "Subagent did not produce a properly formatted "
                        "test script. Expected "
                        "===TEST_SCRIPT_START===...===TEST_SCRIPT_END=== "
                        "markers.\n\n"
                        f"Raw response (first 1000 chars): {response[:1000]}"
                    ),
                    command="generate",
                    is_error=True,
                )

        # Extract metadata JSON
        f2p_tests: list[str] = []
        p2p_tests: list[str] = []

        meta_match = re.search(
            r"===TEST_METADATA_START===\s*\n(.*?)\n\s*===TEST_METADATA_END===",
            response,
            re.DOTALL,
        )
        if meta_match:
            try:
                metadata = json.loads(meta_match.group(1).strip())
                f2p_tests = metadata.get("fail_to_pass_tests", [])
                p2p_tests = metadata.get("pass_to_pass_tests", [])
            except json.JSONDecodeError:
                logger.warning(
                    "Failed to parse test metadata JSON, "
                    "falling back to regex extraction"
                )

        # Fallback: extract test function names from the script itself
        if not f2p_tests and not p2p_tests:
            all_test_funcs = re.findall(
                r"def (test_\w+)\s*\(", script_content
            )
            for func_name in all_test_funcs:
                if func_name.startswith("test_f2p_") or func_name.startswith(
                    "test_fail_"
                ):
                    f2p_tests.append(func_name)
                elif func_name.startswith(
                    "test_p2p_"
                ) or func_name.startswith("test_pass_"):
                    p2p_tests.append(func_name)
                elif any(
                    kw in func_name.lower()
                    for kw in ["regression", "existing", "unchanged"]
                ):
                    p2p_tests.append(func_name)
                else:
                    # Default: treat as F2P
                    f2p_tests.append(func_name)

        # Save the test script under the workspace root
        self._generator_dir.mkdir(exist_ok=True)
        script_path = self._generator_dir / "test_issue.py"
        if script_path.exists() and script_path.stat().st_size > 0:
            # Sub-agent already wrote and self-verified the file; trust it
            # (parsing the text response can introduce markdown fences)
            script_content = script_path.read_text()
        else:
            script_path.write_text(script_content)
        script_path.chmod(0o755)

        # Save metadata for the run command
        meta_path = self._generator_dir / "test_metadata.json"
        meta_path.write_text(
            json.dumps(
                {
                    "fail_to_pass_tests": f2p_tests,
                    "pass_to_pass_tests": p2p_tests,
                },
                indent=2,
            )
        )

        # Return absolute path to avoid confusion
        rel_script_path = str(script_path)

        f2p_list = (
            "\n".join(f"  - {t}" for t in f2p_tests)
            if f2p_tests
            else "  (none identified)"
        )
        p2p_list = (
            "\n".join(f"  - {t}" for t in p2p_tests)
            if p2p_tests
            else "  (none identified)"
        )

        message = (
            f"Test script generated successfully!\n\n"
            f"**Test script**: {rel_script_path}\n\n"
            f"**FAIL_TO_PASS tests** ({len(f2p_tests)}):\n{f2p_list}\n\n"
            f"**PASS_TO_PASS tests** ({len(p2p_tests)}):\n{p2p_list}\n\n"
            f"Next steps:\n"
            f'1. Run: test_generator(command="run", '
            f'test_script_path="{rel_script_path}")\n'
            f"2. Make your code changes\n"
            f"3. Run again to verify fix"
        )

        return TestGeneratorObservation(
            command="generate",
            test_script_path=rel_script_path,
            fail_to_pass_tests=f2p_tests,
            pass_to_pass_tests=p2p_tests,
            content=[TextContent(text=message)],
            is_error=False,
        )

    def _run_tests(
        self, action: "TestGeneratorAction"
    ) -> TestGeneratorObservation:
        """Execute a generated test script and parse results."""
        if not action.test_script_path:
            return TestGeneratorObservation.from_text(
                text="test_script_path is required for 'run' command",
                command="run",
                is_error=True,
            )

        repo_path = (
            Path(action.repo_path) if action.repo_path else self._workspace
        )

        # Resolve script path: try absolute first, then relative to repo,
        # then relative to workspace
        test_script = Path(action.test_script_path)
        if test_script.is_absolute() and test_script.exists():
            script_path = test_script
        elif (repo_path / action.test_script_path).exists():
            script_path = repo_path / action.test_script_path
        elif (self._workspace / action.test_script_path).exists():
            script_path = self._workspace / action.test_script_path
        else:
            return TestGeneratorObservation.from_text(
                text=(
                    f"Test script not found. Tried:\n"
                    f"  - {action.test_script_path}\n"
                    f"  - {repo_path / action.test_script_path}\n"
                    f"  - {self._workspace / action.test_script_path}"
                ),
                command="run",
                is_error=True,
            )

        # Load metadata to know F2P vs P2P
        meta_path = self._generator_dir / "test_metadata.json"
        f2p_tests: list[str] = []
        p2p_tests: list[str] = []
        if meta_path.exists():
            try:
                metadata = json.loads(meta_path.read_text())
                f2p_tests = metadata.get("fail_to_pass_tests", [])
                p2p_tests = metadata.get("pass_to_pass_tests", [])
            except (json.JSONDecodeError, OSError):
                logger.warning("Failed to load test metadata")

        try:
            # Build run command with setup
            setup_prefix = ""
            if action.setup_commands:
                setup_prefix = " && ".join(action.setup_commands) + " && "

            # Use -v --tb=short (no -x so all tests run even if some fail)
            test_cmd = (
                f"python -m pytest {script_path} -v --tb=short 2>&1"
            )
            full_cmd = f"{setup_prefix}{test_cmd}"

            result = subprocess.run(
                ["bash", "-lc", full_cmd],
                capture_output=True,
                text=True,
                timeout=600,
                cwd=str(repo_path),
            )

            stdout = result.stdout
            stderr = result.stderr
            full_output = stdout + "\n" + stderr

            # Parse pytest output for individual test results
            all_expected = f2p_tests + p2p_tests
            test_results = self._parse_pytest_output(
                full_output, all_expected
            )

            # Calculate counts
            f2p_passed = sum(
                1 for t in f2p_tests if test_results.get(t) == "PASSED"
            )
            f2p_failed = sum(
                1
                for t in f2p_tests
                if test_results.get(t) in ("FAILED", "ERROR")
            )
            p2p_passed = sum(
                1 for t in p2p_tests if test_results.get(t) == "PASSED"
            )
            p2p_failed = sum(
                1
                for t in p2p_tests
                if test_results.get(t) in ("FAILED", "ERROR")
            )
            errors = sum(
                1 for v in test_results.values() if v == "ERROR"
            )

            # Build message
            message = (
                f"Test execution results:\n\n"
                f"**F2P tests** ({len(f2p_tests)} total): "
                f"{f2p_passed} passed, {f2p_failed} failed\n"
                f"**P2P tests** ({len(p2p_tests)} total): "
                f"{p2p_passed} passed, {p2p_failed} failed\n"
                f"**Errors**: {errors}\n\n"
                f"**Detailed results:**\n"
            )
            for test_name, status in test_results.items():
                test_type = "F2P" if test_name in f2p_tests else "P2P"
                message += f"  [{test_type}] {test_name}: {status}\n"

            total = len(f2p_tests) + len(p2p_tests)
            total_passed = f2p_passed + p2p_passed
            if total > 0 and total_passed == total and errors == 0:
                message += "\nAll tests passed!\n"
            elif total > 0:
                message += f"\n{total_passed}/{total} tests passed.\n"

            # Truncate output for observation
            max_output = 5000
            truncated_stdout = stdout[:max_output] + (
                "..." if len(stdout) > max_output else ""
            )
            truncated_stderr = stderr[:max_output] + (
                "..." if len(stderr) > max_output else ""
            )

            return TestGeneratorObservation(
                command="run",
                test_results=test_results,
                f2p_passed_count=f2p_passed,
                f2p_failed_count=f2p_failed,
                p2p_passed_count=p2p_passed,
                p2p_failed_count=p2p_failed,
                error_count=errors,
                stdout=truncated_stdout,
                stderr=truncated_stderr,
                content=[TextContent(text=message)],
                is_error=False,
            )

        except subprocess.TimeoutExpired:
            return TestGeneratorObservation.from_text(
                text="Test execution timed out (>10 minutes)",
                command="run",
                is_error=True,
            )
        except Exception as e:
            logger.error(f"Failed to run tests: {e}", exc_info=True)
            return TestGeneratorObservation.from_text(
                text=f"Failed to run tests: {str(e)}",
                command="run",
                is_error=True,
            )

    def _parse_pytest_output(
        self, output: str, expected_tests: list[str]
    ) -> dict[str, str]:
        """Parse pytest verbose output to extract per-test results."""
        results: dict[str, str] = {}

        for line in output.split("\n"):
            for test_name in expected_tests:
                if test_name in line:
                    if "PASSED" in line:
                        results[test_name] = "PASSED"
                    elif "FAILED" in line:
                        results[test_name] = "FAILED"
                    elif "ERROR" in line:
                        results[test_name] = "ERROR"

        # Mark any tests not found in output as ERROR
        for test_name in expected_tests:
            if test_name not in results:
                results[test_name] = "ERROR"

        return results
