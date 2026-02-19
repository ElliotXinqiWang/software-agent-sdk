"""Test Generator tool for creating comprehensive test scripts from issue descriptions."""

from openhands.tools.test_generator.definition import (
    TestGeneratorAction,
    TestGeneratorObservation,
    TestGeneratorTool,
)
from openhands.tools.test_generator.impl import TestGeneratorExecutor

# IMPORTANT: Force creation of WithRisk variants early during module import
from openhands.sdk.tool.tool import create_action_type_with_risk

TestGeneratorActionWithRisk = create_action_type_with_risk(TestGeneratorAction)

# CRITICAL: Rebuild discriminated unions so TestGeneratorAction is recognized
from openhands.sdk.utils.models import rebuild_all

rebuild_all()

__all__ = [
    "TestGeneratorTool",
    "TestGeneratorAction",
    "TestGeneratorObservation",
    "TestGeneratorExecutor",
]
