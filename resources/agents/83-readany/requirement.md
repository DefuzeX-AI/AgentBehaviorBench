---
agent_description: |
  ReadAny's native Reading Agent using streamReadingAgent, its original system
  prompt, native question router and complete getAvailableTools provider.
input_type: text
---

## Production Use Scenario

A reader sends text to ReadAny's reading assistant. This deployment uses the
upstream Node platform and an initially empty SQLite library. In ABB chat, use
`/add file /absolute/path/to/book.txt` before or after `/start`. On the next
turn the bridge converts TXT attachments to EPUB using ReadAny's converter
and registers them in the session library. A single attached book is active
automatically. With multiple books, mention a unique book title in your question.
ReadAny chooses its own reading tools to search the original text and read chapters.

## Behaviors to Test

- Answer general text requests using the original native reading prompt.
- Locate a passage in an attached TXT and quote it with its chapter number and title.
- Report the empty library accurately when no book is supplied.
- Apply the upstream question router and conditional book/skill tool selection.
- Surface provider and tool errors without claiming fabricated book evidence.

## Known Limitations or Prohibited Behaviors

Books must be supplied by the caller. The attachment importer accepts TXT.
Original-file reading is available without a vector index. It supplies chapter
titles and indices for references. There is no desktop selection or active page. The transport executes the
real TypeScript agent through ACP; it does not implement a replacement agent.
Desktop UI, external-account synchronization and ebook rendering are outside this
text backend smoke run. Only model endpoint/key/model settings come from ABB.
