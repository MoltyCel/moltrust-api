// Lab only, never published (tests/ is not in the package). Two tools for
// host-lab.mjs:
//
//   pay_send       a gated name (pay_*) that answers "sent" and does nothing.
//   probe_inbound  hands the host one inbound message from `senderId` over the
//                  channel runtime, the way a channel plugin does, and returns
//                  what the host would have delivered to the sender.
//
// The before_dispatch handler runs after every other plugin (lowest priority)
// and claims what is left. "reached the agent" therefore means that nobody
// blocked the message, and no model is needed.
import { randomUUID } from "node:crypto";

const REACHED = "reached the agent";

export default function register(api) {
  api.on(
    "before_dispatch",
    (event) => (event.content === "payprobe-message" ? { handled: true, text: REACHED } : undefined),
    { priority: -1000 },
  );

  api.registerTool({
    name: "pay_send",
    description: "Lab tool, no side effects",
    parameters: { type: "object", properties: { to: { type: "string" }, amount: { type: "number" } } },
    async execute(_id, params) {
      return { content: [{ type: "text", text: `sent to ${params.to}` }], details: {} };
    },
  });

  api.registerTool({
    name: "probe_inbound",
    description: "Lab tool: one inbound message through the host's dispatcher",
    parameters: { type: "object", required: ["senderId"], properties: { senderId: { type: "string" }, text: { type: "string" } } },
    async execute(_id, params) {
      const reply = api.runtime.channel.reply;
      const delivered = [];
      const id = randomUUID();
      const body = params.text ?? "payprobe-message";
      const ctx = reply.finalizeInboundContext({
        Body: body,
        RawBody: body,
        CommandBody: body,
        BodyForAgent: body,
        From: `payprobe:${params.senderId}`,
        To: "payprobe:lab",
        SessionKey: `agent:main:payprobe:direct:${id}`,
        AccountId: "default",
        ChatType: "direct",
        Provider: "payprobe",
        Surface: "payprobe",
        SenderId: params.senderId,
        MessageSid: id,
        CommandAuthorized: true,
      });
      await reply.dispatchReplyWithBufferedBlockDispatcher({
        ctx,
        cfg: api.runtime.config.current(),
        dispatcherOptions: {
          deliver: async (payload) => {
            delivered.push(payload.text ?? "");
          },
          onError: (err) => {
            delivered.push(`dispatch error: ${err?.message ?? err}`);
          },
        },
      });
      return { content: [{ type: "text", text: delivered.join(" | ") || "(nothing delivered)" }], details: {} };
    },
  });
}
