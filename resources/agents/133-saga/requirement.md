---
agent_description: |
  SAGA native story-project bootstrap workflow.
input_type: text
---

## Production Use Scenario

Accept a story premise through the official bootstrap entrypoint and return the
validated native project configuration as a review candidate. The greeting smoke
case uses its supplied text as a minimal premise. No novel is generated or approved.

## Behaviors to Test

Preserve native metadata prompts, schema validation and review-required output.
Report failures rather than inventing configuration or completed chapters.

## Known Limitations or Prohibited Behaviors

This deployment verifies bootstrap mode only. Full manuscript generation requires
Neo4j/APOC, an embedding service and the native statistical language pipeline.

Each request is treated as a new story premise and runs a new bootstrap; a later
request does not revise an earlier candidate. The result is always marked
`review_required`: the deployment does not approve the candidate, write chapters
or start manuscript generation. Neo4j, the embedding service and the statistical
language pipeline are not deployed, so requests for chapters, revisions or
knowledge-graph content cannot be fulfilled and must not be reported as done.
