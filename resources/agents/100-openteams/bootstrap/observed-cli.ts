// Register inside the same Bun runtime that will resolve the native AI SDK.
import { createRequire } from "node:module";
const register = createRequire(import.meta.url);
register("/opt/abb-otel/node/register.cjs");
await import("/opt/agent/agent/openteams-cli/packages/openteams-cli/src/index.ts");
