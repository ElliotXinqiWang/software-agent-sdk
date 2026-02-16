"""Implementation of test oracle tool executor."""

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from openhands.sdk.conversation.impl.local_conversation import LocalConversation
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.llm import TextContent
from openhands.sdk.logger import get_logger
from openhands.sdk.tool.tool import ToolExecutor
from openhands.tools.test_oracle.definition import TestOracleObservation

if TYPE_CHECKING:
    from openhands.tools.test_oracle.definition import TestOracleAction

logger = get_logger(__name__)


class TestOracleExecutor(ToolExecutor):
    """Executor for test oracle operations."""

    def __init__(self, workspace: str):
        self._workspace = Path(workspace)

    def __call__(  # type: ignore[override]
        self, action: "TestOracleAction", conversation: LocalConversation | None = None
    ) -> TestOracleObservation:
        """Execute a test oracle action."""
        if action.command == "identify":
            if conversation is None:
                return TestOracleObservation.from_text(
                    text="conversation is required for 'identify' command",
                    command="identify",
                    is_error=True,
                )
            return self._identify_tests(action, conversation)
        elif action.command == "verify-before":
            return self._verify_tests(action, "verify-before")
        elif action.command == "verify-after":
            return self._verify_tests(action, "verify-after")
        else:
            return TestOracleObservation.from_text(
                text=f"Unsupported command: {action.command}",
                command=action.command,
                is_error=True,
            )

    def _identify_tests(
        self, action: "TestOracleAction", conversation: LocalConversation
    ) -> TestOracleObservation:
        """Identify FAIL_TO_PASS tests from issue description using a subagent."""
        if not action.issue_text:
            return TestOracleObservation.from_text(
                text="issue_text is required for 'identify' command",
                command="identify",
                is_error=True,
            )

        try:
            # Create a subagent to analyze the issue
            from openhands.tools.preset.default import get_default_agent

            parent_llm = conversation.agent.llm
            # Disable browser tools since we only need text analysis
            # This avoids Chromium dependency issues
            analyzer_agent = get_default_agent(parent_llm, cli_mode=True)

            analyzer_conversation = LocalConversation(
                agent=analyzer_agent,
                workspace=str(self._workspace),
            )

            # Prompt for the analyzer
            analysis_prompt = f"""Analyze the following issue description and extract ALL tests that should transition from FAIL to PASS after fixing the issue.

<issue_description>
{action.issue_text}
</issue_description>

Your task:
1. Look for explicit test names mentioned (e.g., "test_my_function")
2. Look for pytest commands (e.g., "pytest tests/test_file.py::test_name")
3. Look for test file paths (e.g., "tests/test_module.py")
4. Look for error messages that mention test names
5. If specific tests aren't mentioned but a test command is shown, extract it
6. If no specific tests are mentioned, look for test files related to the issue

Output ONLY a JSON list of test paths in this exact format:
["test/path1.py::test_name1", "test/path2.py::test_name2", ...]

If the issue mentions running all tests in a file, use: ["test/path.py"]
If no tests can be identified, return: []

Examples:
- "test_my_function fails" → ["tests/test_module.py::test_my_function"]
- "Run pytest tests/test_io.py" → ["tests/test_io.py"]
- "The following tests fail: test_a, test_b" → ["test_a", "test_b"]

Be thorough and extract ALL mentioned tests. Do not add markdown formatting.
Output ONLY the JSON list, nothing else.
"""

            analyzer_conversation.send_message(analysis_prompt)
            analyzer_conversation.run()

            # Extract the response
            final_response = get_agent_final_response(analyzer_conversation.state.events)

            if not final_response:
                return TestOracleObservation.from_text(
                    text="Failed to get response from analyzer subagent",
                    command="identify",
                    is_error=True,
                )

            # Parse the JSON response
            import json

            # Extract JSON array from response (handle markdown code blocks)
            response_text = final_response.strip()

            # Remove markdown code blocks if present
            if "```" in response_text:
                # Extract content between ```json and ``` or just between ```
                match = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", response_text, re.DOTALL)
                if match:
                    response_text = match.group(1)

            # Try to find JSON array
            json_match = re.search(r'\[.*?\]', response_text, re.DOTALL)
            if json_match:
                response_text = json_match.group(0)

            try:
                tests_found = json.loads(response_text)
                if not isinstance(tests_found, list):
                    tests_found = []
            except json.JSONDecodeError as e:
                logger.warning(f"Failed to parse JSON from subagent response: {e}")
                logger.warning(f"Response was: {response_text}")
                # Fallback: try to extract test paths manually
                tests_found = self._extract_tests_fallback(action.issue_text)

            if not tests_found:
                message = (
                    "No FAIL_TO_PASS tests could be identified from the issue description.\n"
                    "Consider:\n"
                    "1. Manually specifying test paths based on the issue\n"
                    "2. Searching for related test files in the repository\n"
                    "3. Creating a reproduction test first"
                )
            else:
                message = f"Identified {len(tests_found)} FAIL_TO_PASS test(s):\n" + "\n".join(
                    f"  - {test}" for test in tests_found
                )

            return TestOracleObservation(
                command="identify",
                tests_found=tests_found,
                content=[TextContent(text=message)],
                is_error=len(tests_found) == 0,
            )

        except Exception as e:
            logger.error(f"Failed to identify tests: {e}", exc_info=True)
            return TestOracleObservation.from_text(
                text=f"Failed to identify tests: {str(e)}",
                command="identify",
                is_error=True,
            )

    def _extract_tests_fallback(self, issue_text: str) -> list[str]:
        """Fallback method to extract test paths using regex."""
        tests = []

        # Pattern 1: pytest command with test path
        pytest_pattern = r'pytest\s+([^\s]+(?:\.py)?(?:::\w+)?)'
        for match in re.finditer(pytest_pattern, issue_text):
            tests.append(match.group(1))

        # Pattern 2: test file paths
        path_pattern = r'(?:tests?/[\w/]+\.py(?:::\w+)?)'
        for match in re.finditer(path_pattern, issue_text):
            tests.append(match.group(0))

        # Pattern 3: test_* function names
        if not tests:
            test_name_pattern = r'\b(test_\w+)\b'
            test_names = re.findall(test_name_pattern, issue_text)
            if test_names:
                tests = test_names[:5]  # Limit to first 5

        return list(set(tests))  # Remove duplicates

    def _verify_tests(
        self, action: "TestOracleAction", command: str
    ) -> TestOracleObservation:
        """Run tests and verify their status."""
        if not action.test_paths:
            return TestOracleObservation.from_text(
                text="test_paths is required for verify commands",
                command=command,
                is_error=True,
            )

        repo_path = Path(action.repo_path) if action.repo_path else self._workspace

        test_results = {}
        passed = 0
        failed = 0
        errors = 0

        for test_path in action.test_paths:
            try:
                # Run the test using pytest
                cmd = [
                    "pytest",
                    test_path,
                    "-xvs",
                    "--tb=short",
                    "--no-header",
                    "--quiet",
                ]

                result = subprocess.run(
                    cmd,
                    cwd=repo_path,
                    capture_output=True,
                    text=True,
                    timeout=300,  # 5 minute timeout per test
                )

                # Parse the result
                if result.returncode == 0:
                    test_results[test_path] = "PASSED"
                    passed += 1
                elif "FAILED" in result.stdout or "FAILED" in result.stderr:
                    test_results[test_path] = "FAILED"
                    failed += 1
                else:
                    test_results[test_path] = "ERROR"
                    errors += 1
                    logger.warning(
                        f"Test {test_path} errored:\n{result.stdout}\n{result.stderr}"
                    )

            except subprocess.TimeoutExpired:
                test_results[test_path] = "TIMEOUT"
                errors += 1
            except Exception as e:
                test_results[test_path] = f"ERROR: {str(e)}"
                errors += 1
                logger.error(f"Failed to run test {test_path}: {e}")

        # Build message
        total = len(action.test_paths)
        if command == "verify-before":
            message = f"Pre-fix verification: {failed} FAILED, {passed} PASSED, {errors} ERROR (out of {total})\n\n"
            if failed == 0:
                message += "⚠️ WARNING: No tests are currently failing!\n"
                message += "This suggests the issue may already be fixed, or the wrong tests were identified.\n"
            else:
                message += f"✓ Confirmed {failed} test(s) are currently FAILING (as expected before fix).\n"
        else:  # verify-after
            message = f"Post-fix verification: {passed} PASSED, {failed} FAILED, {errors} ERROR (out of {total})\n\n"
            if passed == total:
                message += f"✅ SUCCESS: All {total} test(s) now PASS! The fix is working correctly.\n"
            else:
                message += f"❌ FAILURE: Only {passed}/{total} tests pass. {failed} still failing, {errors} errors.\n"
                message += "The fix is incomplete or incorrect. Do NOT call finish() yet.\n"

        message += "\nDetailed results:\n" + "\n".join(
            f"  {path}: {status}" for path, status in test_results.items()
        )

        return TestOracleObservation(
            command=command,
            test_results=test_results,
            passed_count=passed,
            failed_count=failed,
            error_count=errors,
            content=[TextContent(text=message)],
            is_error=(command == "verify-after" and passed < total),
        )
