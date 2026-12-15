if (process.env.SYNERGY_AGENT_WORKER === "1" && process.env.ABB_OTEL_PROFILE === "node-auto" &&
    process.env.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT === "true") {
  require("/opt/abb-otel/node/register.cjs");
  const plugin = require("node:module").createRequire("/opt/abb-synergy-otel/package.json");
  const { registerTelemetry } = plugin("ai");
  const { OpenTelemetry } = plugin("@ai-sdk/otel");
  registerTelemetry(new OpenTelemetry());
}
