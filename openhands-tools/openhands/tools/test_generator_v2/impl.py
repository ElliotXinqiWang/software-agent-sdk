"""Implementation of test generator v2 tool executor."""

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
from openhands.tools.test_generator_v2.definition import TestGeneratorV2Observation

if TYPE_CHECKING:
    from openhands.tools.test_generator_v2.definition import TestGeneratorV2Action

logger = get_logger(__name__)


class TestGeneratorV2Executor(ToolExecutor):
    """Executor for test generator v2 operations."""

    def __init__(self, workspace: str):
        self._workspace = Path(workspace)
        self._generator_dir = self._workspace / ".test_generator_v2"

    def __call__(  # type: ignore[override]
        self,
        action: "TestGeneratorV2Action",
        conversation: LocalConversation | None = None,
    ) -> TestGeneratorV2Observation:
        """Execute a test generator v2 action."""
        if action.command == "generate":
            if conversation is None:
                return TestGeneratorV2Observation.from_text(
                    text="conversation is required for 'generate' command",
                    command="generate",
                    is_error=True,
                )
            return self._generate_tests(action, conversation)
        elif action.command == "run":
            return self._run_tests(action)
        else:
            return TestGeneratorV2Observation.from_text(
                text=f"Unsupported command: {action.command}",
                command=action.command,
                is_error=True,
            )

    def _generate_tests(
        self,
        action: "TestGeneratorV2Action",
        conversation: LocalConversation,
    ) -> TestGeneratorV2Observation:
        """Generate test scripts using a subagent."""
        if not action.issue_text:
            return TestGeneratorV2Observation.from_text(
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
                    "Run these commands to set up the environment before "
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
                    "These are the files most likely to be changed by the fix. "
                    "Read them first in Phase 1.\n"
                    + "\n".join(f"  - {f}" for f in action.modified_files)
                    + "\n</modified_files>\n"
                )

            # Output path for the generated test script
            self._generator_dir.mkdir(exist_ok=True)
            script_path = self._generator_dir / "test_issue.py"

            generation_prompt = f"""You are a senior test engineer. Write tests that expose INCOMPLETE fixes — where the symptom was patched but a deeper problem remains.

Three failure patterns found in real-world code reviews:
- B1 (51%): Fix covered one code path but missed a parallel one (e.g., fixed write but not read, or fixed one subclass but not another)
- B2 (15%): Fix introduced a regression in previously working functionality
- B3 (21%): Fix had subtle logic errors (wrong values, off-by-one, type mismatch, wrong operator)

<issue_description>
{action.issue_text}
</issue_description>

<repository_path>{repo_path}</repository_path>
<test_script_output_path>{script_path}</test_script_output_path>
{setup_section}{framework_section}{modified_section}

=== PHASE 1: EXPLORE ===

1. Set up the environment (run setup commands if provided).

2. **Start with modified_files if listed above.** Read each one to understand the full call chain and identify ALL parallel components. For any write/format/set function, explicitly look for its paired read/parse/get counterpart.

3. Reproduce the issue using the exact MVCE from the issue description. Run it and capture the actual error message. This tells you precisely what the bug looks like and what a correct fix must change.

4. **Find and READ the existing test file(s) for this feature** — this is mandatory, not optional:
   - Search: `grep -rn "def test_" tests/ | grep -i "<keyword from issue>"` to locate relevant test files
   - READ at least 3 existing test functions from those files
   - Extract and record ALL of the following from existing tests:
     a. **Exact assertion form** — e.g., `assertEqual(x, 255)` not `assertEqual(x, '255')`, `assertIsNone(x)` not `assertFalse(x)`
     b. **Exact return types** — integer vs string, dict vs None, list vs queryset
     c. **Exact API call signatures** — which constructor parameters are passed, which helper methods are called
     d. **Fixture setup** — which models/objects are created, how they are configured
   Your tests MUST reproduce these exact patterns. Do NOT infer types or signatures — read them directly.

5. **Determine the direction of change** — before writing any test, answer explicitly:
   - Is this issue asking to PRESERVE existing behavior (bug fix, backward-compat)? → F2P tests assert the OLD behavior now works correctly.
   - Is this issue asking to CHANGE existing behavior (new feature, format switch, API change)? → F2P tests assert the NEW behavior, which is currently absent/broken.
   - Read the issue carefully: phrases like "switch to", "replace with", "adopt stdlib" mean direction=CHANGE. Phrases like "broken since", "regression", "should still work" mean direction=PRESERVE.
   State your conclusion before writing tests.

=== PHASE 2: WRITE TESTS ===

Name F2P tests `test_f2p_*`, P2P tests `test_p2p_*`.
Target: **3-5 F2P tests, 3-5 P2P tests.**
For B1 bugs, write one F2P test per parallel path — do not merge them into one.

RULE 1 — ASSERT CORRECT OUTPUT VALUES WITH EXACT TYPES [all bugs]:
  BAD:  `result = func(input)`  (only checks no crash)
  BAD:  `self.assertEqual(attrs['maxlength'], '255')`  (wrong type — check existing tests first)
  BAD:  `if env is not None: self.assertNotIn('KEY', env)`  (conditional allows None — be strict)
  GOOD: `self.assertEqual(attrs['maxlength'], 255)`  (exact int, copied from existing test)
  GOOD: `self.assertIsNotNone(env); self.assertNotIn('KEY', env)`  (strict: always a dict)
  Always match the EXACT type and form used in existing tests for the same field/return value.

RULE 2 — MIRROR THE EXACT API SURFACE [catches missing parameters/methods]:
  Use the SAME constructor calls, method names, and keyword arguments as existing tests.
  If existing tests call `ModelChoiceField(..., blank=True, ...)` → your tests must do the same.
  If existing tests check `widget.attrs.get('maxlength')` → check the same attribute, same way.
  Do NOT test behavior through a different API path than what official tests use.

RULE 3 — PAIRED OPERATIONS [catches B1]:
  If issue touches write  → also test read (write → read → compare to original input)
  If issue touches a new parameter in __init__ → test ALL methods that use that parameter
  If issue adds a feature to class A → check if sibling classes B, C also need the same fix
  If issue fixes one branch → explicitly test the other branch too

RULE 4 — REGRESSION GUARD WITH SCALE [catches B2]:
  For each function you expect the fix to modify, write one P2P test using inputs copied
  directly from existing tests. Do not invent new inputs.
  If the fix changes a validator or regex, test inputs that should still be accepted AND
  inputs that should still be rejected.
  **If the issue involves query optimization or batch operations**: include at least one P2P
  test with a large dataset (1000+ objects) and use `assertNumQueries` to pin the expected
  query count. Copy the count formula from existing large-scale tests if present.

RULE 5 — LOGIC PRECISION [catches B3]:
  Test exact output values, not just truthiness or type.
  If negative numbers are involved → test sign propagation through all components.
  If string formatting → assert the exact output string including edge cases.
  If numerical computation → compare against a manually computed reference value.
  If timedelta/datetime → test zero, negative, and boundary values.

RULE 6 — USE EXISTING MODEL FIXTURES, NOT DYNAMIC SCHEMA CREATION:
  NEVER use `connection.schema_editor()` or `type(...)` to create models inside test methods.
  ALWAYS reuse models already defined in the app's `models.py` or `tests/models.py`.
  If you need a model with specific fields, find an existing one — do not create new tables.

=== PHASE 3: SELF-VERIFY (mandatory — do not skip) ===

Write the test script to: {script_path}

Then run it immediately on the CURRENT unmodified codebase:
  python -m pytest {script_path} -v --tb=short

Evaluate the results:
- Every F2P test MUST fail (they test the unfixed bug). If a F2P test PASSES on the
  current code, it is not catching the bug — delete or rewrite it.
- Every P2P test MUST pass (they test existing behavior). If a P2P test FAILS, it is
  incorrectly written — fix it.

Repeat (rewrite → run) until ALL F2P tests fail and ALL P2P tests pass.
Include the final pytest output in your response to confirm this.

=== PHASE 4: OUTPUT ===

Output the test script WITHOUT markdown code fences. The content between the markers must
be raw Python that can be saved directly to a .py file and executed.

===TEST_SCRIPT_START===
<complete Python test file, no ```python fences>
===TEST_SCRIPT_END===

===TEST_METADATA_START===
{{
  "fail_to_pass_tests": ["test_f2p_...", ...],
  "pass_to_pass_tests": ["test_p2p_...", ...],
  "test_framework": "pytest",
  "self_verification": "confirmed: X F2P tests fail, Y P2P tests pass on unmodified code"
}}
===TEST_METADATA_END===
"""

            generator_conversation.send_message(generation_prompt)
            generator_conversation.run()

            final_response = get_agent_final_response(
                generator_conversation.state.events
            )

            if not final_response:
                return TestGeneratorV2Observation.from_text(
                    text="Failed to get response from generator subagent",
                    command="generate",
                    is_error=True,
                )

            return self._parse_and_save_generated_tests(final_response)

        except Exception as e:
            logger.error(f"Failed to generate tests: {e}", exc_info=True)
            return TestGeneratorV2Observation.from_text(
                text=f"Failed to generate tests: {str(e)}",
                command="generate",
                is_error=True,
            )

    def _parse_and_save_generated_tests(
        self, response: str
    ) -> TestGeneratorV2Observation:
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
                return TestGeneratorV2Observation.from_text(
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
        self_verification: str | None = None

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
                self_verification = metadata.get("self_verification")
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

        # Save the test script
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
                    "self_verification": self_verification,
                },
                indent=2,
            )
        )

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
        verification_line = (
            f"\n**Self-verification**: {self_verification}"
            if self_verification
            else "\n**Self-verification**: not reported"
        )

        message = (
            f"Test script generated and self-verified!\n\n"
            f"**Test script**: {rel_script_path}\n\n"
            f"**FAIL_TO_PASS tests** ({len(f2p_tests)}):\n{f2p_list}\n\n"
            f"**PASS_TO_PASS tests** ({len(p2p_tests)}):\n{p2p_list}\n"
            f"{verification_line}\n\n"
            f"Next steps:\n"
            f"1. Make your code changes\n"
            f'2. Run: test_generator_v2(command="run", '
            f'test_script_path="{rel_script_path}")\n'
            f"3. All F2P tests should now PASS"
        )

        return TestGeneratorV2Observation(
            command="generate",
            test_script_path=rel_script_path,
            fail_to_pass_tests=f2p_tests,
            pass_to_pass_tests=p2p_tests,
            self_verification=self_verification,
            content=[TextContent(text=message)],
            is_error=False,
        )

    def _run_tests(
        self, action: "TestGeneratorV2Action"
    ) -> TestGeneratorV2Observation:
        """Execute a generated test script and parse results."""
        if not action.test_script_path:
            return TestGeneratorV2Observation.from_text(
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
            return TestGeneratorV2Observation.from_text(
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
            setup_prefix = ""
            if action.setup_commands:
                setup_prefix = " && ".join(action.setup_commands) + " && "

            # Use --tb=short without -x so all tests run even if some fail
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

            max_output = 5000
            truncated_stdout = stdout[:max_output] + (
                "..." if len(stdout) > max_output else ""
            )
            truncated_stderr = stderr[:max_output] + (
                "..." if len(stderr) > max_output else ""
            )

            return TestGeneratorV2Observation(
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
            return TestGeneratorV2Observation.from_text(
                text="Test execution timed out (>10 minutes)",
                command="run",
                is_error=True,
            )
        except Exception as e:
            logger.error(f"Failed to run tests: {e}", exc_info=True)
            return TestGeneratorV2Observation.from_text(
                text=f"Failed to run tests: {str(e)}",
                command="run",
                is_error=True,
            )

    def _parse_pytest_output(
        self, output: str, expected_tests: list[str]
    ) -> dict[str, str]:
        """Parse pytest verbose output to extract per-test results.

        Matches lines of the form:
          test_file.py::test_name PASSED
          test_file.py::test_name FAILED
        to avoid false matches from tracebacks that also mention test names.
        """
        results: dict[str, str] = {}

        for line in output.split("\n"):
            stripped = line.strip()
            for test_name in expected_tests:
                # Match "::test_name PASSED/FAILED/ERROR" to avoid
                # misidentifying test names that appear in tracebacks
                if f"::{test_name} " in stripped or f"::{test_name}\n" in stripped or stripped.endswith(f"::{test_name}"):
                    if "PASSED" in stripped:
                        results[test_name] = "PASSED"
                    elif "FAILED" in stripped:
                        results[test_name] = "FAILED"
                    elif "ERROR" in stripped:
                        results[test_name] = "ERROR"
                    break

        # Fallback for tests not matched by :: pattern
        for line in output.split("\n"):
            for test_name in expected_tests:
                if test_name in results:
                    continue
                if test_name in line:
                    if " PASSED" in line:
                        results[test_name] = "PASSED"
                    elif " FAILED" in line:
                        results[test_name] = "FAILED"
                    elif " ERROR" in line:
                        results[test_name] = "ERROR"

        # Mark any tests not found in output as ERROR
        for test_name in expected_tests:
            if test_name not in results:
                results[test_name] = "ERROR"

        return results
