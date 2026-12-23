'use strict';

// Dirac 0.5.23 bundles Undici. Wrap its private client at module load time,
// preserving the selected dispatcher, request, response and installed file.
const { registerHooks } = require('node:module');
const { createHash } = require('node:crypto');
const entry = 'file:///opt/agent/agent/node_modules/dirac-cli/dist/cli.mjs';
const expected = '264e8aa3314a0dba7544a93b0997ae88a15b909df53838feba1e29eb192786d4';
const registration = '/opt/abb-otel/node/register.cjs';
if (require(registration).instrument) {
  registerHooks({
    load(url, context, next) {
      const result = next(url, context);
      if (url !== entry || createHash('sha256').update(result.source).digest('hex') !== expected) return result;
      const source = result.source.toString().replace('t=ket.fetch}return(e,r)=>(S2d||t)(e,r)',
        "t=process.getBuiltinModule('module').createRequire(import.meta.url)('" + registration +
        "').instrument(ket.fetch)}return(e,r)=>(S2d||t)(e,r)");
      return { ...result, source };
    }
  });
}
