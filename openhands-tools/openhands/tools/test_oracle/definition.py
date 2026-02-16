"""Test Oracle tool definitions for verifying test transitions."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from openhands.sdk.tool import register_tool
from openhands.sdk.tool.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
)

if TYPE_CHECKING:
    from openhands.sdk.conversation.state import ConversationState


class TestOracleAction(Action):
    """Schema for test oracle operations."""

    command: Literal["identify", "verify-before", "verify-after"] = Field(
        description=(
            "The command to run:\n"
            "- 'identify': Extract FAIL_TO_PASS tests from the issue description\n"
            "- 'verify-before': Run tests before fix to confirm they FAIL\n"
            "- 'verify-after': Run tests after fix to confirm they PASS"
        )
    )
    issue_text: str | None = Field(
        default=None,
        description=(
            "Required for 'identify' command. "
            "The full issue text to analyze for test information."
        ),
    )
    test_paths: list[str] | None = Field(
        default=None,
        description=(
            "Required for 'verify-before' and 'verify-after' commands. "
            "List of test paths to run (e.g., ['tests/test_file.py::test_name'])"
        ),
    )
    repo_path: str | None = Field(
        default=None,
        description="Path to the repository. If not provided, uses current workspace.",
    )


class TestOracleObservation(Observation):
    """Observation from test oracle operations."""

    command: Literal["identify", "verify-before", "verify-after"] = Field(
        description="The command that was executed"
    )
    tests_found: list[str] | None = Field(
        default=None,
        description="For 'identify': list of identified test paths",
    )
    test_results: dict[str, str] | None = Field(
        default=None,
        description=(
            "For 'verify-before'/'verify-after': "
            "Dictionary mapping test path to status (PASSED/FAILED/ERROR)"
        ),
    )
    passed_count: int = Field(
        default=0,
        description="Number of tests that passed",
    )
    failed_count: int = Field(
        default=0,
        description="Number of tests that failed",
    )
    error_count: int = Field(
        default=0,
        description="Number of tests that errored",
    )


class TestOracleTool(ToolDefinition[TestOracleAction, TestOracleObservation]):
    """A tool for identifying and verifying FAIL_TO_PASS test transitions."""

    @classmethod
    def create(
        cls,
        conv_state: "ConversationState",
    ) -> Sequence["TestOracleTool"]:
        """Initialize TestOracleTool.

        Args:
            conv_state: Conversation state (used to get workspace location)

        Returns:
            List containing a single test oracle tool definition
        """
        from openhands.tools.test_oracle.impl import TestOracleExecutor

        tool_description = """**Test Oracle Tool** - Identifies and verifies FAIL_TO_PASS test transitions

This tool helps solve the oracle quality problem by:
1. Explicitly identifying which tests should transition from FAIL to PASS
2. Verifying tests actually FAIL before your fix
3. Verifying tests actually PASS after your fix

**Commands:**

1. **identify** - Extract FAIL_TO_PASS tests from issue description
   - Analyzes the issue text for test names, paths, or pytest commands
   - Spawns a subagent to intelligently parse the issue
   - Returns: List of test paths that should be fixed

   Example:
   ```
   {
     "command": "identify",
     "issue_text": "The test `test_my_function` in tests/test_module.py fails..."
   }
   ```

2. **verify-before** - Run tests before fix to confirm they FAIL
   - Runs the specified tests
   - Records which ones FAIL (expected) vs PASS (unexpected)
   - Returns: Test results showing current status

   Example:
   ```
   {
     "command": "verify-before",
     "test_paths": ["tests/test_module.py::test_my_function"]
   }
   ```

3. **verify-after** - Run tests after fix to confirm they PASS
   - Runs the specified tests
   - Records which ones PASS (success) vs FAIL (fix didn't work)
   - Returns: Test results showing post-fix status

   Example:
   ```
   {
     "command": "verify-after",
     "test_paths": ["tests/test_module.py::test_my_function"]
   }
   ```

**Recommended Workflow:**

```python
# Step 1: At the start, identify FAIL_TO_PASS tests
result = test_oracle(command="identify", issue_text=issue_description)
f2p_tests = result.tests_found

# Step 2: Before making any changes, verify they currently FAIL
result = test_oracle(command="verify-before", test_paths=f2p_tests)
# Expected: failed_count > 0

# Step 3: Make your code changes
# ... your implementation ...

# Step 4: After changes, verify they now PASS
result = test_oracle(command="verify-after", test_paths=f2p_tests)
# Required: passed_count == len(f2p_tests)

# Only call finish() if ALL tests transitioned from FAIL→PASS
```

**Why this matters:**

Analysis of SWE-bench failures shows that agents often:
- Run wrong tests (PASS_TO_PASS tests that were already passing)
- Create custom tests instead of running actual failing tests
- Claim success without verifying the actual test suite

This tool enforces verification against ground truth tests.
"""

        executor = TestOracleExecutor(workspace=conv_state.workspace.working_dir)

        return [
            cls(
                action_type=TestOracleAction,
                observation_type=TestOracleObservation,
                description=tool_description,
                annotations=ToolAnnotations(
                    title="test_oracle",
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=True,
                ),
                executor=executor,
            )
        ]


# Automatically register the tool when this module is imported
register_tool(TestOracleTool.name, TestOracleTool)
