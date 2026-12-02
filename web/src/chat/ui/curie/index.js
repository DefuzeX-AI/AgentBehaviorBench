// Curie chat UI: a named entry for the dataset Curie's workflow reads.
//
// Curie builds its workflow when it receives the first message and reads the
// dataset location only then, so the entry closes once a message has been sent.
// The binding (resources/agents/114-curie/bindings/native_workflow.py) looks for
// the files in /opt/agent/home/dataset.
export default {
  id: 'curie',
  agents: ['curie'],
  uploads: [{
    id: 'dataset',
    label: 'Add dataset',
    directory: 'dataset',
    description: 'The dataset should be added before the chat starts. Curie reads it only when it receives the first message.',
    beforeFirstTurn: true,
  }],
};
