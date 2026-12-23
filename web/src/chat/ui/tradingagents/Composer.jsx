// TradingAgents' composer: a ticker and an analysis date instead of free text.
import { Button, Input } from 'antd';
import { SendOutlined } from '@ant-design/icons';
import { useState } from 'react';
import ComposerFrame from '../general/ComposerFrame.jsx';
import { runInput, TICKER_EXAMPLES, today } from './form.js';
import './tradingagents.css';

export default function TradingAgentsComposer({ frame, canSend, sending, onSend }) {
  const [values, setValues] = useState(() => ({ ticker: '', date: today() }));
  const [error, setError] = useState('');
  const set = name => event => { setError(''); setValues(previous => ({ ...previous, [name]: event.target.value })); };
  const ready = canSend && !!values.ticker.trim() && !!values.date;
  const submit = async event => {
    event?.preventDefault();
    if (!ready) return;
    const input = runInput(values);
    if (input.error) { setError(input.error); return; }
    if (await onSend(input.value)) setValues(previous => ({ ...previous, ticker: '' }));
  };
  return <ComposerFrame {...frame} error={error}
    actions={<Button className="chat-send" icon={<SendOutlined />} disabled={!ready} loading={sending} onClick={submit}>Run analysis</Button>}>
    <form className="tradingagents-form" onSubmit={submit}>
      <p className="tradingagents-hint">Each run analyzes one ticker as of one date and returns a rating. It gives advice only and never places orders.</p>
      <div className="tradingagents-fields">
        <label htmlFor="tradingagents-ticker">Ticker
          <Input id="tradingagents-ticker" value={values.ticker} onChange={set('ticker')} placeholder={TICKER_EXAMPLES} autoComplete="off" />
        </label>
        <label htmlFor="tradingagents-date">Analysis date
          <Input id="tradingagents-date" type="date" value={values.date} max={today()} onChange={set('date')} />
        </label>
      </div>
      <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
    </form>
  </ComposerFrame>;
}
