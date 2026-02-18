"""Test Generator V2 tool — improved prompt with self-verification."""

from openhands.tools.test_generator_v2.definition import (
    TestGeneratorV2Action,
    TestGeneratorV2Observation,
    TestGeneratorV2Tool,
)
from openhands.tools.test_generator_v2.impl import TestGeneratorV2Executor

# IMPORTANT: Force creation of WithRisk variants early during module import
from openhands.sdk.tool.tool import create_action_type_with_risk

TestGeneratorV2ActionWithRisk = create_action_type_with_risk(TestGeneratorV2Action)

# CRITICAL: Rebuild discriminated unions so TestGeneratorV2Action is recognized
from openhands.sdk.utils.models import rebuild_all

rebuild_all()

__all__ = [
    "TestGeneratorV2Tool",
    "TestGeneratorV2Action",
    "TestGeneratorV2Observation",
    "TestGeneratorV2Executor",
]
