// The Workbench's Files view: the folders of the Agent container that the chat
// worker records (its working directory and the added-files folder), shown
// with the file tree and file preview of the Case replay page.
import { useEffect, useMemo, useState } from 'react';
import { Alert, Empty, Spin } from 'antd';
import ReplayFileContent from '../cases/ReplayFileContent.jsx';
import ReplayFiles from '../cases/ReplayFiles.jsx';
import { loadArchive } from '../cases/replayArchive.js';
import '../cases/replay.css';
import { CONTAINER_ROOTS, containerFiles } from './chatModel.js';

export default function ChatFiles({ api, phase }) {
  const [archives, setArchives] = useState(null);
  const [error, setError] = useState('');
  const [file, setFile] = useState(null);
  const started = !!phase && !['preparing', 'starting'].includes(phase);
  const live = started && phase !== 'ended';
  useEffect(() => {
    if (!started) return undefined;
    const controller = new AbortController();
    let timer;
    async function load() {
      try {
        const loaded = await Promise.all(CONTAINER_ROOTS.map(async root =>
          ({ root, archive: await loadArchive(`${api}/files?root=${root}`, controller.signal) })));
        if (controller.signal.aborted) return;
        setArchives(old => JSON.stringify(old) === JSON.stringify(loaded) ? old : loaded);
        setError('');
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.message);
      } finally {
        // Files change while the Agent works; one last read follows the end of the chat.
        if (live && !controller.signal.aborted) timer = setTimeout(load, 2500);
      }
    }
    load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api, started, live]);
  const model = useMemo(() => containerFiles(archives || []), [archives]);
  if (!started) return <div className="trajectory-empty"><Empty description="Files appear once the Agent has started" /></div>;
  if (!archives) return <div className="trajectory-empty">{error ? <Alert type="warning" title={error} /> : <Spin />}</div>;
  if (!model.roots.length) return <div className="trajectory-empty">
    <Empty description="No folder of the Agent container was recorded for this chat" />
    {model.warnings.map(warning => <Alert key={warning} type="warning" title={warning} />)}
  </div>;
  const [root, ...rest] = (file || '').split('/');
  const entry = model.entries.find(([path]) => path === file)?.[1];
  return <div className="chat-files">
    {error && <Alert type="warning" title={`Not refreshed: ${error}`} />}
    {model.warnings.map(warning => <Alert key={warning} type="warning" title={warning} />)}
    <ReplayFiles entries={model.entries} changes={model.changes} latestEvent={model.latest} workspace="Agent container"
      titles={model.titles} roots={model.roots} selected={file} onSelect={setFile} />
    <div className="chat-file-content">
      {file ? <ReplayFileContent key={`${file}:${entry?.blob || 'absent'}`} entry={entry} label={`${model.titles[root]}/${rest.join('/')}`}
        url={entry?.blob ? `${api}/files?root=${root}&blob=${entry.blob}` : null} />
        : <p className="replay-muted">Select a file to see its content. A, M and D mark what was added, modified or deleted since the Agent started.</p>}
    </div>
  </div>;
}
