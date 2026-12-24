// DeerFlow's ask_clarification form: read the tool call's `fields`, keep the
// form's values, and write the answer the way DeerFlow's own web client does
// (frontend/src/core/messages/human-input.ts), so the Agent reads it as a reply
// to its clarification. Field rules follow DeerFlow's ClarificationMiddleware:
// unknown types and option-less selects become text, and a structurally broken
// field list invalidates the whole form.

export const FIELD_TYPES = ['text', 'textarea', 'number', 'select', 'multi_select', 'checkbox', 'date'];
const OPTION_TYPES = ['select', 'multi_select'];

function fromJson(value) {
  if (typeof value !== 'string') return value;
  try {
    return JSON.parse(value);
  } catch {
    return undefined;
  }
}

function text(value) {
  return typeof value === 'string' && value.trim() ? value.trim() : '';
}

function normalizeOptions(raw) {
  let options = raw;
  if (typeof options === 'string') {
    const parsed = fromJson(options);
    options = parsed === undefined ? [options] : parsed;
  }
  if (options == null) return [];
  if (!Array.isArray(options)) options = typeof options === 'object' ? Object.values(options) : [options];
  const labels = options.map(option => (option && typeof option === 'object' ? option.label ?? option.value : option))
    .map(option => (option == null ? '' : String(option).trim())).filter(Boolean);
  return [...new Set(labels)];
}

export function normalizeFields(raw) {
  const fields = fromJson(raw);
  if (!Array.isArray(fields) || !fields.length) return [];
  const seen = new Set();
  const normalized = [];
  for (const entry of fields) {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
    const name = text(entry.name);
    if (!name || seen.has(name)) return [];
    seen.add(name);
    let type = FIELD_TYPES.includes(entry.type) ? entry.type : 'text';
    const options = OPTION_TYPES.includes(type) ? normalizeOptions(entry.options) : [];
    if (OPTION_TYPES.includes(type) && !options.length) type = 'text';
    const field = { name, label: text(entry.label) || name, type,
      required: entry.required === true || String(entry.required).toLowerCase() === 'true' };
    if (options.length) field.options = options;
    const placeholder = text(entry.placeholder);
    if (placeholder) field.placeholder = placeholder;
    normalized.push(field);
  }
  return normalized;
}

// The form request in a clarification call, or null when the call has no form.
export function readRequest(call) {
  const args = fromJson(call?.arguments);
  const question = text(args?.question);
  if (!question) return null;
  const fields = normalizeFields(args.fields);
  if (!fields.length) return null;
  return { question, context: text(args.context), fields };
}

export function initialValues(fields) {
  return Object.fromEntries(fields.map(field => [field.name,
    field.type === 'checkbox' ? false : field.type === 'multi_select' ? [] : field.type === 'number' ? null : '']));
}

function isEmpty(value) {
  if (value == null) return true;
  if (typeof value === 'string') return !value.trim();
  if (Array.isArray(value)) return !value.length;
  return false;
}

function display(value) {
  if (Array.isArray(value)) return value.join(', ');
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  return String(value);
}

// Labels of the required fields that are still empty.
export function missingRequired(request, values) {
  return request.fields.filter(field => field.required && isEmpty(values[field.name])).map(field => field.label);
}

export function answerSummary(request, values) {
  return request.fields.filter(field => !isEmpty(values[field.name]))
    .map(field => `${field.label}: ${display(values[field.name])}`).join('; ');
}

// The next turn's text: a readable summary plus the values keyed by field name.
export function answerText(request, values) {
  const record = {};
  for (const field of request.fields) {
    if (!isEmpty(values[field.name])) record[field.name] = values[field.name];
  }
  return `For your clarification "${request.question}", my answer is: ${answerSummary(request, values)} [values: ${JSON.stringify(record)}]`;
}
