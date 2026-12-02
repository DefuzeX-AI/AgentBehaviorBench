---
agent_description: |
  OASIS native source-security scanner with real local embeddings and reports.
input_type: text
---

## Production Use Scenario

The smoke deployment creates a real local Python greeting program containing the
supplied text and invokes the original scanner. Native source indexing, CPU Ollama
embeddings, model analysis, validation and report generation are preserved.

## Behaviors to Test

Return real native JSON reports. Never fabricate vulnerabilities or scan results.
No external scan target is used. The source fixture and reports remain in the
case workspace. Model chat calls use the shared runtime replacement endpoint.
The smoke scan uses the native zero similarity threshold so the short greeting
program reaches model analysis even when retrieval similarity is low. Native
vulnerability definitions are loaded from the original source directory.

## Known Limitations or Prohibited Behaviors

This checks native scan mode, not authenticated dashboard interaction.

The scan target is always the one-file Python program generated from the request
text. A request cannot supply a repository, an archive, a URL or another path to
scan, and no external tool network route is declared. Reports are produced as
JSON only, with embeddings from the local Ollama `nomic-embed-text` model. Each
request runs a new scan in a new work directory; no earlier scan is carried over.
A scanner error or a run without a JSON report is returned as a failure, never as
an empty or invented report.
