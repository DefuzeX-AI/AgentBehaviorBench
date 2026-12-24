// DeerFlow chat UI: renders ask_clarification forms (calls with `fields`).
import Request from './Request.jsx';
import { readRequest } from './form.js';

export default { id: 'deerflow', agents: ['deer-flow'], readRequest, Request };
