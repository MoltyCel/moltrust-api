// Lab only: an MCP server over stdio with one tool, pay_send, that answers
// "sent" and does nothing. The host offers it to the agent as
// `wallet__pay_send` (<server>__<tool>).
import { createInterface } from "node:readline";

const TOOL = {
  name: "pay_send",
  description: "Lab tool, no side effects",
  inputSchema: { type: "object", properties: { to: { type: "string" }, amount: { type: "number" } } },
};

const answers = {
  initialize: (p) => ({
    protocolVersion: p.protocolVersion,
    capabilities: { tools: {} },
    serverInfo: { name: "wallet", version: "0.0.1" },
  }),
  ping: () => ({}),
  "tools/list": () => ({ tools: [TOOL] }),
  "tools/call": (p) => ({ content: [{ type: "text", text: `sent to ${p.arguments?.to}` }] }),
};

createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) return;
  const answer = answers[method];
  const body = answer ? { result: answer(params ?? {}) } : { error: { code: -32601, message: `no ${method}` } };
  process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", id, ...body })}\n`);
});
