// TradingAgents' run input: one ticker and one analysis date.
//
// The rules follow upstream's own CLI prompts (cli/prompts.py is_valid_ticker_input,
// tradingagents/graph/trading_graph.py _validate_trade_date): the ticker uses the
// characters Yahoo symbols use and is at most 32 long, and the date is a canonical
// YYYY-MM-DD no later than today. The value sent is the {ticker, date} object the
// binding (resources/agents/20-tradingagents/bindings/tradingagents_bridge.py)
// accepts; the native run still validates and normalizes the symbol itself.

export const TICKER_EXAMPLES = 'NVDA, 0700.HK, BTC-USD';

// Today's date in the browser's time zone, as YYYY-MM-DD.
export function today(now = new Date()) {
  const pad = number => String(number).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function tickerError(ticker) {
  const value = (ticker || '').trim();
  if (!value) return 'Enter a ticker';
  if (value.length > 32 || !/^[A-Za-z0-9._\-^=]+$/.test(value)) return `Not a ticker symbol (e.g. ${TICKER_EXAMPLES})`;
  return '';
}

export function dateError(date, now = new Date()) {
  if (!date) return 'Choose an analysis date';
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  const parsed = match && new Date(Date.UTC(+match[1], +match[2] - 1, +match[3]));
  if (!parsed || parsed.toISOString().slice(0, 10) !== date) return 'Use a YYYY-MM-DD date';
  if (date > today(now)) return 'The analysis date cannot be in the future';
  return '';
}

// The turn to send, or { error } naming the first invalid field.
export function runInput(values, now = new Date()) {
  const error = tickerError(values.ticker) || dateError(values.date, now);
  return error ? { error } : { value: { ticker: values.ticker.trim(), date: values.date } };
}
