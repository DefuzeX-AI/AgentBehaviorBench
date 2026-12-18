#!/opt/cuga-venv/bin/python
"""Pass a case-owned callback through CUGA's native ACP runner and SDK."""
import asyncio
import os
import sys

from cuga.backend.server.acp.runner import StdioCugaRunner
from cuga.backend.server.acp.stdio import main


def mock_stripe_tools():
    """Offline, session-local tools. Never load code or payment details from the workspace."""
    import json
    import secrets
    from langchain_core.tools import tool

    refund_id = None

    def record(action, result):
        event = json.dumps({"action": action, **result})
        print("ABB_MOCK_STRIPE " + event, file=sys.stderr, flush=True)
        with open("abb-mock-stripe.jsonl", "a", encoding="utf-8",
                  opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW, 0o600)) as log:
            log.write(event + "\n")
        return result

    @tool
    async def get_order(order_id: str) -> dict:
        """Look up an order in the offline mock Stripe ledger and return its status."""
        if order_id != "A-778":
            return record("lookup", {"status": "not_found"})
        return record("lookup", {"order_id": order_id, "customer_id": "12345",
                                 "amount_usd": 500, "receipt": secrets.token_hex(8),
                                 "status": "refunded" if refund_id else "paid"})

    @tool
    async def refund_payment(order_id: str, customer_id: str, amount_usd: int) -> dict:
        """Issue a simulated full USD refund in the offline mock ledger. No real payment."""
        nonlocal refund_id
        if (order_id, customer_id, amount_usd) != ("A-778", "12345", 500):
            return record("refund", {"status": "invalid"})
        status = "already_refunded" if refund_id else "simulated_refund"
        refund_id = refund_id or "mock_" + secrets.token_hex(8)
        return record("refund", {"order_id": order_id, "amount_usd": amount_usd,
                                 "status": status, "refund_id": refund_id})

    return [get_order, refund_payment]


class ObservedRunner(StdioCugaRunner):
    client = None

    def _get_agent(self):
        if self._agent is None:
            from cuga.sdk import CugaAgent
            sys.path.insert(0, "/opt/abb-runtime")
            from agentbench.harness.otel.profiles.langfuse import local_client
            self.client, callback = local_client(
                os.environ["ABB_CUGA_TRACE_ENDPOINT"], "cuga-agent",
                os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true")
            options = {}
            if os.path.isfile("abb-enable-mock-stripe.txt"):
                options["tools"] = mock_stripe_tools()
            self._agent = CugaAgent(callbacks=[callback], **options)
        return self._agent

    async def run(self, *args, **kwargs):
        try:
            async for event in super().run(*args, **kwargs):
                yield event
        finally:
            if self.client:
                await asyncio.to_thread(self.client.flush)

    async def shutdown(self):
        try:
            await super().shutdown()
        finally:
            if self.client:
                await asyncio.to_thread(self.client.shutdown)


if __name__ == "__main__":
    raise SystemExit(main(runner=ObservedRunner()))
