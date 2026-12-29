# Synthetic ATIF merge fixtures

Each JSON file specifies the expected step order, source attribution, tool
receipts and child ownership for one scenario in `tests/atif_merge_scenarios.py`.
The test builds the corresponding wire, trace and ACP inputs in a fresh
temporary directory. The outlines are independent expectations.

The scenarios include two text turns, concurrent tools, nine model calls,
a partial trace, a second prompt delayed by seven seconds, a child active
across two turns and parallel children with a missing turn. The last case
places an unassigned model span 40 ms before an unassigned wire-only call.
Neither has a provable child owner.
