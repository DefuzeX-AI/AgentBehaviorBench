# ATIF 1.8 storage in ABB builder 33

Keep the trajectory and its sibling `media/` directory together. Offline
exports write to the destination and never add files to the evidence source.
Capture and final snapshots share content-addressed files in the run directory.
Pure in-memory generation and previews keep inline media.

For user messages and observation content, ABB recognizes canonical Base64 in
typed JSON media blocks and data URIs. A relative path replaces the payload.
The same object's `extra.abb.media` lists its path, SHA-256, byte size, MIME
type and zero-based character offset in the stored string. A `data_uri` flag
retains the original URI form. Unrecognized or ambiguous data remains inline.
No URL is fetched. Model messages, reasoning, tool arguments, and repeated
text remain intact. To recover a standalone inline copy for a consumer, call
`restore_media(document, directory)` from `agentbench.trajectory.atif.media`
on a copy of the parsed JSON. It verifies content and restores strings in place.

ABB evidence lists can contain `{"file":"logs/network.jsonl","line_start":7,"line_end":19}`.
Both endpoints are inclusive and one-based. Single lines and whole-file
references still use `line` with an integer or null. Use
`agentbench.trajectory.atif.slim.iter_pointers(refs)` to read both encodings
in order. Only consecutive references to the same file are grouped. Source
records, step IDs and annotation positions do not change.
