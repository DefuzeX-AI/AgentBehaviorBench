// Open Code Review chat UI: what to prepare before the Agent starts.
//
// OCR reviews the code in its workspace, and its launcher
// (resources/agents/58-open-code-review/bootstrap/launch.py) commits whatever
// is there as the Git baseline when the Agent starts. Files therefore have to
// be in the workspace before the start; the unit's agent.toml declares that
// (evaluation.workspace.initial_state = "fixture") and the server enforces it.
export default {
  id: 'open-code-review',
  agents: ['open-code-review'],
  prepare: {
    description: 'Open Code Review reviews the code in its workspace. Add the files or the project folder to review, '
      + 'or use the sample project, then start the Agent and send /scan to review them.',
  },
};
