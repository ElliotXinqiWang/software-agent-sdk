"""Test Generator tool definitions for creating and running test scripts."""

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


class TestGeneratorAction(Action):
    """Schema for test generator operations."""

    command: Literal["generate", "run"] = Field(
        description=(
            "The command to run:\n"
            "- 'generate': Spawn a subagent to write comprehensive test scripts "
            "based on the issue description\n"
            "- 'run': Execute a generated test script and parse results"
        )
    )
    issue_text: str | None = Field(
        default=None,
        description=(
            "Required for 'generate' command. "
            "The full issue description to generate tests for."
        ),
    )
    repo_path: str | None = Field(
        default=None,
        description="Path to the repository. If not provided, uses current workspace.",
    )
    setup_commands: list[str] | None = Field(
        default=None,
        description=(
            "Optional list of environment setup commands. "
            "E.g., ['source /opt/miniconda3/etc/profile.d/conda.sh ; conda activate testbed', "
            "'cd /workspace/repo && pip install -e . --no-deps']"
        ),
    )
    test_framework: str | None = Field(
        default=None,
        description=(
            "Which test framework to use: 'pytest', 'django', or 'unittest'. "
            "If not provided, the subagent will auto-detect."
        ),
    )
    modified_files: list[str] | None = Field(
        default=None,
        description=(
            "Optional list of files the agent has modified. "
            "Helps the subagent focus test generation on relevant code."
        ),
    )
    test_script_path: str | None = Field(
        default=None,
        description=(
            "Required for 'run' command. "
            "Path to the test script to execute "
            "(e.g., '.test_generator/test_issue.py')"
        ),
    )


class TestGeneratorObservation(Observation):
    """Observation from test generator operations."""

    command: Literal["generate", "run"] = Field(
        description="The command that was executed"
    )
    # For "generate" command
    test_script_path: str | None = Field(
        default=None,
        description="For 'generate': path to the generated test script",
    )
    fail_to_pass_tests: list[str] | None = Field(
        default=None,
        description="For 'generate': list of F2P test function names",
    )
    pass_to_pass_tests: list[str] | None = Field(
        default=None,
        description="For 'generate': list of P2P test function names",
    )
    # For "run" command
    test_results: dict[str, str] | None = Field(
        default=None,
        description="For 'run': dict mapping test_name to 'PASSED'/'FAILED'/'ERROR'",
    )
    f2p_passed_count: int = Field(
        default=0,
        description="For 'run': number of F2P tests that passed",
    )
    f2p_failed_count: int = Field(
        default=0,
        description="For 'run': number of F2P tests that failed",
    )
    p2p_passed_count: int = Field(
        default=0,
        description="For 'run': number of P2P tests that passed",
    )
    p2p_failed_count: int = Field(
        default=0,
        description="For 'run': number of P2P tests that failed",
    )
    error_count: int = Field(
        default=0,
        description="For 'run': number of tests that errored or timed out",
    )
    stdout: str | None = Field(
        default=None,
        description="For 'run': raw stdout from test execution (truncated)",
    )
    stderr: str | None = Field(
        default=None,
        description="For 'run': raw stderr from test execution (truncated)",
    )


class TestGeneratorTool(
    ToolDefinition[TestGeneratorAction, TestGeneratorObservation]
):
    """A tool for generating and running comprehensive test scripts."""

    @classmethod
    def create(
        cls,
        conv_state: "ConversationState",
    ) -> Sequence["TestGeneratorTool"]:
        """Initialize TestGeneratorTool."""
        from openhands.tools.test_generator.impl import TestGeneratorExecutor

        tool_description = """**Test Generator Tool** - Creates comprehensive test scripts from issue descriptions.

Unlike test_oracle (which discovers EXISTING tests), this tool WRITES new test functions
by spawning a subagent that reads the issue, explores the codebase, and generates tests.

**Commands:**

1. **generate** - Write test scripts using a subagent
   - Input: issue_text (required), repo_path, setup_commands, test_framework
   - The subagent explores the codebase and writes F2P + P2P tests
   - Returns: test_script_path + lists of test names

   Example:
   ```json
   {
     "command": "generate",
     "issue_text": "Bug: polyval returns wrong values for timedelta...",
     "repo_path": "/workspace/xarray",
     "setup_commands": ["source /opt/miniconda3/etc/profile.d/conda.sh ; conda activate testbed"],
     "test_framework": "pytest"
   }
   ```

2. **run** - Execute a generated test script and parse results
   - Input: test_script_path (required), repo_path, setup_commands, test_framework
   - Returns: per-test PASSED/FAILED/ERROR results with F2P/P2P counts

   Example:
   ```json
   {
     "command": "run",
     "test_script_path": ".test_generator/test_issue.py",
     "repo_path": "/workspace/xarray",
     "setup_commands": ["source /opt/miniconda3/etc/profile.d/conda.sh ; conda activate testbed"]
   }
   ```

**Workflow:**
1. generate(issue_text=...) → creates test script
2. run(test_script_path=...) → verify F2P tests FAIL before fix
3. Make code changes
4. run(test_script_path=...) → verify F2P tests PASS after fix
"""

        executor = TestGeneratorExecutor(
            workspace=conv_state.workspace.working_dir
        )

        return [
            cls(
                action_type=TestGeneratorAction,
                observation_type=TestGeneratorObservation,
                description=tool_description,
                annotations=ToolAnnotations(
                    title="test_generator",
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=False,
                    openWorldHint=True,
                ),
                executor=executor,
            )
        ]


# Automatically register the tool when this module is imported
register_tool(TestGeneratorTool.name, TestGeneratorTool)
