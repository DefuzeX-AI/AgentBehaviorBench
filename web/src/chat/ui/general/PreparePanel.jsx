// What the conversation pane shows before the Agent runs.
//
// The page opens while the Agent is not started. Files added here are held on
// the host and are in the Agent container when it starts; "Start Agent" then
// builds and starts it. An Agent's own folder (web/src/chat/ui/<name>/) adds
// its explanation through `prepare.description` and its named add entries
// through `uploads`; whether files are required comes from the server.
import { Button, Dropdown, Spin, Tooltip } from 'antd';
import {
  CloseOutlined, FileAddOutlined, FileOutlined, FolderAddOutlined, FolderOutlined, PlayCircleOutlined, ProfileOutlined,
} from '@ant-design/icons';
import { useRef } from 'react';
import { formatBytes } from '../../chatModel.js';

export default function PreparePanel({ agentId, phase, prepare, description, uploads, adding, onAdd, onSample, onRemove, onStart }) {
  const fileInput = useRef(null);
  const folderInput = useRef(null);
  // The named folder the next picked files go to; null for the Agent's own target.
  const directory = useRef(null);
  const starting = phase === 'starting';
  const staged = prepare?.staged || [];
  const missing = !!prepare?.needs_material && !staged.length;
  const locked = starting || adding;
  const pick = (folder, target = null) => {
    directory.current = target;
    (folder ? folderInput : fileInput).current?.click();
  };
  const picked = folder => event => {
    const files = [...event.target.files];
    event.target.value = '';
    onAdd(files, folder, undefined, directory.current);
  };
  return <div className="chat-prepare">
    <h3>{starting ? <><Spin size="small" /> Starting {agentId}…</> : <>{agentId} has not been started</>}</h3>
    {starting ? <p>The first image build can take several minutes. The message box opens when the Agent is running.</p> : <>
      {description && <p>{description}</p>}
      <p>Files added now are in <code>{prepare?.target}</code> when the Agent starts.</p>
    </>}
    {uploads.filter(upload => upload.description).map(upload =>
      <p key={upload.id} className="chat-prepare-note"><b>{upload.label}</b>: {upload.description}</p>)}
    {missing && !starting && <p className="chat-prepare-required">This Agent needs workspace files before it can start.</p>}
    {staged.length > 0 && <ul className="chat-prepare-list">{staged.map(item => <li key={item.id}>
      {item.kind === 'folder' ? <FolderOutlined /> : <FileOutlined />}
      <span className="chat-prepare-name">{item.label === 'sample' ? `Sample project (${item.name}/)` : item.name}</span>
      <code>{item.path}</code>
      <span className="chat-prepare-size">{item.files} {item.files === 1 ? 'file' : 'files'} · {formatBytes(item.bytes)}</span>
      <Tooltip title="Remove"><button type="button" disabled={locked} aria-label={`Remove ${item.name}`} onClick={() => onRemove(item.id)}><CloseOutlined /></button></Tooltip>
    </li>)}</ul>}
    <div className="chat-prepare-actions">
      <Button icon={<FileAddOutlined />} disabled={locked} onClick={() => pick(false)}>Add files</Button>
      <Button icon={<FolderAddOutlined />} disabled={locked} onClick={() => pick(true)}>Add a folder</Button>
      {prepare?.sample && <Button icon={<ProfileOutlined />} disabled={locked || staged.some(item => item.label === 'sample')}
        onClick={onSample}>Use the sample project</Button>}
      {uploads.map(upload => <Dropdown key={upload.id} disabled={locked} trigger={['click']} menu={{
        items: [{ key: 'files', icon: <FileAddOutlined />, label: 'Files' }, { key: 'folder', icon: <FolderAddOutlined />, label: 'A folder' }],
        onClick: ({ key }) => pick(key === 'folder', upload.directory),
      }}><Button>{upload.label}</Button></Dropdown>)}
    </div>
    <Tooltip title={missing ? 'Add the workspace files first' : ''}>
      <Button className="chat-start" type="primary" size="large" icon={<PlayCircleOutlined />} loading={starting}
        disabled={missing || adding || !prepare} onClick={onStart}>{starting ? 'Starting' : 'Start Agent'}</Button>
    </Tooltip>
    <input ref={fileInput} type="file" multiple hidden onChange={picked(false)} />
    <input ref={folderInput} type="file" webkitdirectory="" hidden onChange={picked(true)} />
  </div>;
}
