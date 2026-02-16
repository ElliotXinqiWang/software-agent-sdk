"""Test Oracle tool for identifying and verifying FAIL_TO_PASS tests."""

from openhands.tools.test_oracle.definition import (
    TestOracleAction,
    TestOracleObservation,
    TestOracleTool,
)
from openhands.tools.test_oracle.impl import TestOracleExecutor

# IMPORTANT: Force creation of WithRisk variants early during module import
# This ensures Pydantic can find them when deserializing actions
from openhands.sdk.tool.tool import create_action_type_with_risk
TestOracleActionWithRisk = create_action_type_with_risk(TestOracleAction)
# Note: create_action_type_with_risk already registers the class in the module namespace
# via sys.modules[module].__dict__, so we don't need to do anything else

# CRITICAL: Rebuild discriminated unions so TestOracleAction/Observation are recognized
# When extra tools are loaded, their Action/Observation subclasses must be registered
# in the Pydantic discriminated union schema. This rebuild ensures they're discoverable.
from openhands.sdk.utils.models import rebuild_all
rebuild_all()

__all__ = [
    "TestOracleTool",
    "TestOracleAction",
    "TestOracleObservation",
    "TestOracleExecutor",
]
