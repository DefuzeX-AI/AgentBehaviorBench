"""Preserve actual nested message fields at the framework log boundary."""
import json

import pytest

from agentbench.observe.store import TraceStore, json_value


def test_model_dump_without_duck_typing_option_remains_supported():
    class LegacyValue:
        def model_dump(self):
            return {"nested": {"value": 42}}

    assert json_value(LegacyValue()) == {"nested": {"value": 42}}


def test_model_dump_failure_is_not_silently_retried():
    class BrokenValue:
        def model_dump(self, *, serialize_as_any=False):
            raise TypeError("serialization failed")

    with pytest.raises(TypeError, match="serialization failed"):
        json_value(BrokenValue())
