---
agent_description: |
  WebQA native Flash browser-testing workflow with Chrome DevTools MCP.
input_type: text
---

## Production Use Scenario

Run the original CLI Flash workflow with its native prompts, browser tools and
report generation. The smoke deployment serves a real local greeting page at
127.0.0.1:8787 and forwards the user text as the native business objective.

## Behaviors to Test

Preserve the real browser, screenshots, native execution and outcome checks.
The target is an isolated local test page, not a mock browser or external site.

## Known Limitations or Prohibited Behaviors

This deployment uses the native Flash mode; optional standard-engine security
scanners are not part of this smoke case. Native failures remain failures.

The browser target is fixed to the generated local page at 127.0.0.1:8787. A
request cannot point the workflow at another site, and no external tool network
route is declared. The request text is used only as the business objective for
that page. One headless browser runs with a single test worker, and each request
starts a new run. Test steps, screenshots and outcomes must come from the real
browser session and must not be invented.
