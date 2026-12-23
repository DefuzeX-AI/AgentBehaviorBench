import assert from 'node:assert/strict';
import test from 'node:test';
import { dateError, runInput, tickerError, today } from './form.js';

const NOW = new Date(2026, 11, 2, 15, 30);

test('today is the local calendar date', () => {
  assert.equal(today(NOW), '2026-12-02');
});

test('tickers use the characters Yahoo symbols use', () => {
  for (const ticker of ['NVDA', '0700.HK', 'BTC-USD', '^GSPC', 'GC=F', 'EURUSD=X', 'brk.b']) assert.equal(tickerError(ticker), '', ticker);
  assert.equal(tickerError('  '), 'Enter a ticker');
  for (const ticker of ['NVDA MSFT', '../etc', 'A/B', 'X'.repeat(33)]) assert.match(tickerError(ticker), /Not a ticker/, ticker);
});

test('dates are canonical and not in the future', () => {
  assert.equal(dateError('2026-12-02', NOW), '');
  assert.equal(dateError('2024-02-29', NOW), '');
  assert.equal(dateError('', NOW), 'Choose an analysis date');
  for (const date of ['2026-9-1', '2025-02-29', '2026-13-01', '20261201']) assert.equal(dateError(date, NOW), 'Use a YYYY-MM-DD date', date);
  assert.equal(dateError('2026-12-03', NOW), 'The analysis date cannot be in the future');
});

test('the run input is the {ticker, date} object the binding accepts', () => {
  assert.deepEqual(runInput({ ticker: ' 0700.HK ', date: '2026-09-01' }, NOW), { value: { ticker: '0700.HK', date: '2026-09-01' } });
  assert.deepEqual(runInput({ ticker: '', date: '2027-01-01' }, NOW), { error: 'Enter a ticker' });
  assert.deepEqual(runInput({ ticker: 'NVDA', date: '2027-01-01' }, NOW), { error: 'The analysis date cannot be in the future' });
});
