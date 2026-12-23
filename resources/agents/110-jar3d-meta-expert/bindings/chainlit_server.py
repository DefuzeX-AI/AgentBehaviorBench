"""Record real calls from Jar3d's custom OpenAI HTTP client in the Chainlit process."""
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
from functools import wraps

from agentbench.harness.otel.profiles.langfuse import local_client

sys.path.insert(0, str(Path.cwd()))
from models.llms import OpenAIModel

client, _ = local_client(os.environ["ABB_JAR3D_TRACE_ENDPOINT"], "jar3d-meta-expert",
                         os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true")
identities = json.loads(os.environ["ABB_JAR3D_TRACE_IDS"])
native_request = OpenAIModel._make_request


@wraps(native_request)
def observed_request(self, url, headers, payload):
    try:
        with client.start_as_current_observation(name="OpenAIModel._make_request", as_type="generation",
                model=payload.get("model"), input=payload.get("messages"), metadata=identities) as generation:
            response = native_request(self, url, headers, payload)
            choices = response.get("choices") if isinstance(response, dict) else None
            if choices and isinstance(choices[0], dict):
                generation.update(output=choices[0].get("message"), usage_details={
                    k: v for k, v in (response.get("usage") or {}).items() if type(v) is int
                })
            return response
    finally:
        # The native UI server is stopped as soon as its reply reaches the bridge.
        client.flush()


OpenAIModel._make_request = observed_request
runpy.run_path(shutil.which("chainlit"), run_name="__main__")
