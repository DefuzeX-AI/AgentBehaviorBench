"""Observe the pinned OASIS OpenAI client in the CLI process."""
import json
import sys

from agentbench.harness.otel.model_client import ModelCall
from oasis import main
from oasis.backends.openai_compat import OpenAICompatClient

original = OpenAICompatClient._post_json


def post(self, path, payload, timeout=None):
    if path != "/chat/completions":
        return original(self, path, payload, timeout)
    call = ModelCall(json.dumps(payload).encode(), "oasis.openai")
    result = original(self, path, payload, timeout)
    call.feed(json.dumps(result).encode())
    call.finish()
    return result


OpenAICompatClient._post_json = post
sys.argv[0] = "oasis"
raise SystemExit(main())
