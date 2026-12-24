import test from 'node:test';
import assert from 'node:assert/strict';
import { answerText, initialValues, missingRequired, normalizeFields, readRequest } from './form.js';
import { adapterFor, adapterRequest } from '../registry.js';
import { clarificationCalls } from '../../chatModel.js';

// A form DeerFlow sent in a real chat.
const ARGS = {
  question: '这个题目可以有很多种理解，我先确认几个关键点，避免研究方向跑偏：',
  clarification_type: 'ambiguous_requirement',
  context: '"Benchmark + trajectory" 在不同领域含义差别很大，需要先锁定领域和产出形式。',
  fields: [
    { name: 'domain', label: '研究方向/领域', type: 'select', required: true,
      options: ['LLM/Agent 的 trajectory 评测', '自动驾驶轨迹预测/规划 benchmark', '其他（请在补充说明里写）'] },
    { name: 'focus', label: '最想重点回答的问题', type: 'textarea', required: false,
      placeholder: '例如：现有 benchmark 怎么评价轨迹质量？' },
    { name: 'output', label: '产出形式', type: 'select', required: true,
      options: ['系统性文献综述（带引用、对比表格）', '完整研究报告（综述 + 对比 + gap + 建议）'] },
    { name: 'scale', label: '篇幅与时间范围', type: 'select', required: false, options: ['精简版', '标准版'] },
    { name: 'notes', label: '补充说明', type: 'textarea', required: false, placeholder: '已有指定论文/会议等' },
  ],
};
const CALL = { function_name: 'ask_clarification', arguments: ARGS };

test('a DeerFlow form keeps its question, context, field types and placeholders', () => {
  const request = readRequest(CALL);
  assert.equal(request.question, ARGS.question);
  assert.equal(request.context, ARGS.context);
  assert.deepEqual(request.fields.map(field => [field.name, field.type, field.required]), [
    ['domain', 'select', true], ['focus', 'textarea', false], ['output', 'select', true],
    ['scale', 'select', false], ['notes', 'textarea', false],
  ]);
  assert.equal(request.fields[1].placeholder, '例如：现有 benchmark 怎么评价轨迹质量？');
  assert.deepEqual(request.fields[3].options, ['精简版', '标准版']);
  assert.deepEqual(readRequest({ arguments: JSON.stringify(ARGS) }), request);
});

test('the answer follows DeerFlow\'s own form reply and skips empty fields', () => {
  const request = readRequest(CALL);
  const values = { ...initialValues(request.fields), domain: 'LLM/Agent 的 trajectory 评测', output: '系统性文献综述（带引用、对比表格）' };
  assert.deepEqual(missingRequired(request, initialValues(request.fields)), ['研究方向/领域', '产出形式']);
  assert.deepEqual(missingRequired(request, values), []);
  assert.equal(answerText(request, values),
    `For your clarification "${ARGS.question}", my answer is: 研究方向/领域: LLM/Agent 的 trajectory 评测; 产出形式: 系统性文献综述（带引用、对比表格）`
    + ' [values: {"domain":"LLM/Agent 的 trajectory 评测","output":"系统性文献综述（带引用、对比表格）"}]');
});

test('checkboxes, multi-selects and numbers are written like DeerFlow writes them', () => {
  const request = readRequest({ arguments: { question: 'Q', fields: [
    { name: 'ok', type: 'checkbox' }, { name: 'tags', type: 'multi_select', options: '["a","b"]' }, { name: 'n', type: 'number' },
  ] } });
  assert.deepEqual(initialValues(request.fields), { ok: false, tags: [], n: null });
  assert.equal(answerText(request, { ok: true, tags: ['a', 'b'], n: 3 }),
    'For your clarification "Q", my answer is: ok: yes; tags: a, b; n: 3 [values: {"ok":true,"tags":["a","b"],"n":3}]');
});

test('fields follow DeerFlow\'s normalization rules', () => {
  assert.deepEqual(normalizeFields([{ name: 'a', type: 'color' }, { name: 'b', type: 'select', options: [] }]).map(field => field.type),
    ['text', 'text']);
  assert.deepEqual(normalizeFields([{ name: 'a' }, { name: 'a' }]), []);
  assert.deepEqual(normalizeFields([{ label: 'no name' }]), []);
  assert.equal(readRequest({ arguments: { question: 'Pick', options: ['x'] } }), null);
  assert.equal(readRequest({ arguments: { fields: ARGS.fields } }), null);
});

test('the adapter is found by Agent ID and reads the turn\'s clarification call', async () => {
  const adapter = { agents: ['deer-flow'], readRequest };
  assert.equal(adapterFor([adapter], 'deer-flow'), adapter);
  assert.equal(adapterFor([adapter], 'openclaw'), null);
  assert.equal(adapterFor([adapter], undefined), null);
  const user = { source: 'user', extra: { abb: { evidence: [{ file: 'steps/0001/input.json' }] } } };
  const calls = clarificationCalls({ steps: [user, { source: 'agent', llm_call_count: 1, tool_calls: [CALL] }] });
  assert.equal(adapterRequest(adapter, calls.get(1)).fields.length, 5);
  assert.equal(adapterRequest({ readRequest: () => { throw new Error('bad'); } }, CALL), null);
});
