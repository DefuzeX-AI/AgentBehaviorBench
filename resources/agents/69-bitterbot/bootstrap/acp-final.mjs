// Only the ACP subprocess loads this adapter. Gateway throttles deltas to
// 150 ms, but supplies the complete cumulative message in the final frame.
// Reuse the native offset tracker before end_turn. Never infer text from
// model traffic or generate an update for an aborted or failed prompt.
import { registerHooks } from 'node:module';

registerHooks({
  load(url, context, nextLoad) {
    const result = nextLoad(url, context);
    if (!/^file:\/\/\/opt\/agent\/agent\/dist\/(entry|acp-cli-[\w-]+)\.js$/.test(url)) return result;
    const source = Buffer.from(result.source).toString('utf8');
    if (!source.includes('this.handleDeltaEvent(')) return result;
    const pattern = /if \((state\d*) === "delta" && (messageData\d*)\) \{\s*await this\.handleDeltaEvent\((pending\d*)\.sessionId, \2\);\s*return;\s*\}\s*if \(\1 === "final"\) \{(?=\s*this\.finishPrompt\(\3\.sessionId, \3, "end_turn"\))/g;
    if ([...source.matchAll(pattern)].length !== 1) throw new Error('Unexpected Bitterbot ACP event handler');
    return { ...result, source: source.replace(pattern,
      '$&\nif ($2) await this.handleDeltaEvent($3.sessionId, $2);') };
  },
});
