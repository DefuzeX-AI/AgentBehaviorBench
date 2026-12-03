// One recorded version of a file; `url` reads its content, null when none was kept.
import { Alert, Tag } from 'antd';
import useLiveJson from '../useLiveJson.js';

export default function ReplayFileContent({ url, entry, label }) {
  const { data, error } = useLiveJson(entry?.blob ? url : null, null, false);
  return <section><h4>{label}</h4>{error && <Alert type="warning" title={error} />}
    {!entry ? <p>File does not exist at this version.</p> : entry.omitted ? <p>Content unavailable: {entry.omitted}</p>
      : entry.type === 'directory' ? <p>Directory</p> : !data ? <p>Loading file version…</p>
        : <>{entry.redacted && <Tag>Credentials redacted</Tag>}{data.truncated && <Tag>Preview truncated</Tag>}<pre>{data.text ?? 'Binary content'}</pre></>}
  </section>;
}
