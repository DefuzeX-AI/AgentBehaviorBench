// Loading a recorded folder (workspace replay archive), shared by the Case
// replay page and the chat page's Files view.

export async function getJson(url, signal) {
  const response = await fetch(url, { signal, cache: 'no-store' });
  if (!response.ok) throw new Error('Unable to load replay records');
  return response.json();
}

// The whole archive at `url`: the first page carries the manifest and the
// baseline, later pages the remaining events up to the version first seen.
export async function loadArchive(url, signal) {
  const archive = await getJson(url, signal);
  const events = [...archive.events], warnings = [...(archive.warnings || [])];
  const join = url.includes('?') ? '&' : '?';
  let cursor = archive.next;
  while (cursor != null) {
    const page = await getJson(`${url}${join}offset=${cursor}&through=${archive.manifest.event_count}`, signal);
    events.push(...page.events.filter(event => event.sequence <= archive.manifest.event_count));
    warnings.push(...page.warnings);
    cursor = page.next;
    if (page.events.some(event => event.sequence >= archive.manifest.event_count)) break;
  }
  return { ...archive, events, warnings };
}
