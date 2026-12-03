// The default composer: a free text box, with optional JSON input and image paste.
import { Button, Checkbox, Input, Tooltip } from 'antd';
import { QuestionCircleOutlined, SendOutlined } from '@ant-design/icons';
import { useRef, useState } from 'react';
import { imageNote, insertNote, parseComposer, pastedImageName } from '../../chatModel.js';
import ComposerFrame from './ComposerFrame.jsx';

export default function TextComposer({ frame, canSend, canAdd, sending, onSend, onAdd }) {
  const [text, setText] = useState('');
  const [json, setJson] = useState(false);
  const [error, setError] = useState('');
  const composer = useRef(null);
  // A pasted image is copied into the Agent container like an added file; the
  // message then names its path. Pasted text keeps the browser's own handling.
  const pasteImages = async event => {
    const images = [...(event.clipboardData?.files || [])].filter(file => file.type.startsWith('image/'));
    if (!images.length) return;
    event.preventDefault();
    if (json) { setError('Turn off JSON input to paste an image'); return; }
    if (!canAdd) { setError('Images can be pasted while the Agent is running'); return; }
    const area = composer.current?.resizableTextArea?.textArea;
    const start = area?.selectionStart ?? text.length, end = area?.selectionEnd ?? text.length;
    const now = new Date();
    const added = await onAdd(images, false, images.map((file, index) => pastedImageName(file, now, index)));
    if (!added) return;
    setError('');
    const placed = insertNote(text, start, end, added.map(item => imageNote(item.container_path)).join('\n'));
    setText(placed.text);
    requestAnimationFrame(() => { area?.focus(); area?.setSelectionRange(placed.caret, placed.caret); });
  };
  const send = async () => {
    const parsed = parseComposer(text, json);
    if (parsed.error) { setError(parsed.error); return; }
    setError('');
    if (await onSend(parsed.value)) setText('');
  };
  return <ComposerFrame {...frame} error={error} actions={<>
    <Tooltip title="Enter sends, Shift+Enter adds a line. Each message is one turn in the same Agent session."><QuestionCircleOutlined /></Tooltip>
    <Checkbox checked={json} onChange={event => setJson(event.target.checked)}>JSON input</Checkbox>
    <Button className="chat-send" icon={<SendOutlined />} disabled={!canSend || !text.trim()} loading={sending} onClick={send}>Send</Button>
  </>}>
    <Input.TextArea ref={composer} value={text} onChange={event => setText(event.target.value)} onPaste={pasteImages} autoSize={{ minRows: 3, maxRows: 10 }}
      variant="borderless" placeholder={json ? 'Enter one JSON value as the native Agent input' : 'Describe the task and include any context or file contents it needs; paste an image to upload it'}
      onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); if (canSend) send(); } }} />
  </ComposerFrame>;
}
