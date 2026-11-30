import { Button, Checkbox, Input, InputNumber, Select } from 'antd';
import { useState } from 'react';
import { answerSummary, answerText, initialValues, missingRequired } from './form.js';
import './deerflow.css';

function Control({ field, value, disabled, onChange }) {
  const choose = field.type === 'multi_select' ? 'Select one or more options' : 'Select an option';
  const common = { id: `deerflow-${field.name}`, disabled,
    placeholder: field.placeholder || (field.options ? choose : undefined) };
  switch (field.type) {
    case 'textarea':
      return <Input.TextArea {...common} value={value} autoSize={{ minRows: 2, maxRows: 8 }} onChange={event => onChange(event.target.value)} />;
    case 'number':
      return <InputNumber {...common} value={value} className="deerflow-number" onChange={next => onChange(next)} />;
    case 'date':
      return <Input {...common} type="date" value={value} onChange={event => onChange(event.target.value)} />;
    case 'select':
      return <Select {...common} value={value || undefined} allowClear options={field.options.map(option => ({ label: option, value: option }))}
        onChange={next => onChange(next ?? '')} />;
    case 'multi_select':
      return <Select {...common} mode="multiple" value={value} allowClear options={field.options.map(option => ({ label: option, value: option }))}
        onChange={next => onChange(next)} />;
    case 'checkbox':
      return <Checkbox id={common.id} disabled={disabled} checked={value} onChange={event => onChange(event.target.checked)}>{field.placeholder || 'Yes'}</Checkbox>;
    default:
      return <Input {...common} value={value} onChange={event => onChange(event.target.value)} />;
  }
}

// DeerFlow's form request: question, context, then one control per field.
export default function DeerFlowRequest({ request, active, disabled, onSubmit }) {
  const [values, setValues] = useState(() => initialValues(request.fields));
  const missing = missingRequired(request, values);
  const answered = !!answerSummary(request, values);
  const ready = !disabled && !missing.length && answered;
  const submit = event => {
    event.preventDefault();
    if (ready) onSubmit(answerText(request, values));
  };
  return <form className="chat-choice deerflow-form" aria-label={request.question} onSubmit={submit}>
    <p>{active ? 'Please fill in the form.' : 'Form requested'}</p>
    <strong className="deerflow-question">{request.question}</strong>
    {request.context && <p className="deerflow-context">{request.context}</p>}
    <div className="deerflow-fields">{request.fields.map(field => <div className="deerflow-field" key={field.name}>
      <label htmlFor={`deerflow-${field.name}`}>{field.label}{field.required && <span className="deerflow-required">*</span>}</label>
      <Control field={field} value={values[field.name]} disabled={disabled}
        onChange={next => setValues(previous => ({ ...previous, [field.name]: next }))} />
    </div>)}</div>
    {active && <div className="deerflow-actions">
      {!!missing.length && <span className="deerflow-missing">Required: {missing.join(', ')}</span>}
      <Button type="primary" htmlType="submit" disabled={!ready}>Submit</Button>
    </div>}
  </form>;
}
