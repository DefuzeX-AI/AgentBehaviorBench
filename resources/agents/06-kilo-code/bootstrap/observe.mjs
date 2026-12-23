// Kilo Code 7.7.5 starts its server with Effect's default tracer, then
// installs the OTel tracer for requests. Read the actual finished ancestor
// from the active fiber. Never derive an ID or a timestamp from its children.
const processors = new Set();
const exported = new Set();
const pending = new Set();
let installed = false;

async function send(root) {
  const span = {
    name: root.name, traceId: root.traceId, spanId: root.spanId,
    kind: 1, startTimeUnixNano: String(root.status.startTime),
    endTimeUnixNano: String(root.status.endTime),
    status: { code: root.status.exit._tag === 'Success' ? 1 : 2 },
  };
  const batch = { resourceSpans: [{ resource: { attributes: [
    { key: 'service.name', value: { stringValue: 'kilo-code' } }
  ] }, scopeSpans: [{ scope: { name: 'abb.instrumentation.kilo.effect' }, spans: [span] }] }] };
  const response = await fetch(process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(batch), signal: AbortSignal.timeout(1000)
  });
  if (!response.ok) throw new Error('Effect span export failed');
  await response.text();
}

function capture() {
  const fiber = globalThis['~effect/Fiber/currentFiber'];
  let root = fiber?.context?.mapUnsafe?.get('effect/Tracer/ParentSpan');
  const processor = root?.span?._spanProcessor;
  if (processor?.forceFlush) processors.add(processor);
  while (root?.parent?._tag === 'Some') root = root.parent.value;
  if (root?.name !== 'Server.listen' || root.parent?._tag !== 'None' || root.span ||
      root.status?._tag !== 'Ended' || !root.status.exit || !root.traceId || !root.spanId ||
      root.status.startTime == null || root.status.endTime == null || exported.has(root.spanId)) return;
  exported.add(root.spanId);
  const request = send(root).catch(() => exported.delete(root.spanId));
  pending.add(request);
  request.finally(() => pending.delete(request));
}

export const Observe = async () => {
  capture();
  if (!installed) {
    installed = true;
    // The CLI calls process.exit() immediately after stdin EOF. Give ended
    // spans a bounded flush, keeping the original exit status and error path.
    const exit = process.exit.bind(process);
    process.stdin.once('end', () => {
      process.exit = (...args) => {
        process.exit = exit;
        const timer = setTimeout(() => exit(...args), 1500);
        Promise.allSettled([...pending, ...Array.from(processors, p => Promise.resolve().then(() => p.forceFlush()))])
          .then(() => { clearTimeout(timer); exit(...args); });
      };
    });
  }
  return { event: messageObserver() };
};

// Kilo disables the provider's AI SDK telemetry. Observe its own session
// processor output instead, scoped by message and step, without intercepting HTTP.
function messageObserver() {
  const steps = new Map();
  return ({event}) => {
    capture();
    if (event?.type !== "message.part.updated") return;
    const part = event.properties?.part;
    if (!part?.messageID || !part.sessionID) return;
    const key = JSON.stringify([part.sessionID, part.messageID]);
    if (part.type === "step-start") {
      steps.set(key, {id: part.id, parts: new Map()});
      return;
    }
    const step = steps.get(key);
    if (!step) return;
    if (part.type === "text" || part.type === "tool") {
      step.parts.set(part.id, part);
    } else if (part.type === "step-finish") {
      steps.delete(key);
      const data = {session: part.sessionID, message: part.messageID, step: step.id,
        reason: part.reason, tokens: part.tokens, text: "", tool_calls: []};
      for (const item of step.parts.values()) {
        if (item.type === "text") data.text += item.text;
        else data.tool_calls.push({id: item.callID, name: item.tool, arguments: item.state?.input});
      }
      process.stderr.write("\nABB_KILO_STEP " + JSON.stringify(data) + "\n");
    }
  };
}
