import assert from "node:assert/strict";
import test from "node:test";
import { CodexAppServerAdapter, type RpcPeer, type RpcPeerFactory } from "../src/codex-app-server.js";
import type { TaskOffer } from "../src/protocol.js";

const task: TaskOffer = {
  id: "task-1", projectId: "project-1", ownerId: "owner-1", title: "Implement a feature", goal: "Do the work",
  acceptanceCriteria: "Tests pass", status: "AwaitingApproval", revision: 7,
  decisions: [{ title: "Use Postgres", decision: "Store the record centrally" }],
  threads: [{ title: "API shape", messages: [{ body: "Keep the context small" }] }],
};

class FakePeer implements RpcPeer {
  calls: Array<{ kind: string; method: string; params?: Record<string, unknown> }> = [];
  handler?: (method: string, params: Record<string, unknown>) => void;
  async request<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    this.calls.push({ kind: "request", method, params });
    const result = method === "thread/start" ? { thread: { id: "thread-1" } }
      : method === "turn/start" ? { turn: { id: "turn-1" } } : {};
    return result as T;
  }
  notify(method: string, params: Record<string, unknown> = {}): void { this.calls.push({ kind: "notify", method, params }); }
  onNotification(handler: (method: string, params: Record<string, unknown>) => void): void { this.handler = handler; }
  async close(): Promise<void> { this.calls.push({ kind: "close", method: "close" }); }
}

class FakeFactory implements RpcPeerFactory {
  readonly peer = new FakePeer();
  create(handler: (method: string, params: Record<string, unknown>) => void): RpcPeer {
    this.peer.onNotification(handler);
    return this.peer;
  }
}

test("Codex adapter initializes a bounded local task turn", async () => {
  const factory = new FakeFactory();
  const updates: string[] = [];
  const adapter = new CodexAppServerAdapter({
    executable: "codex",
    versionProbe: () => "codex-cli 1.0",
    peerFactory: factory,
    resolveWorkspaceRoot: async () => "/repo/.agentboard-task",
    onUpdate: (_task, _kind, text) => updates.push(text),
  });
  await adapter.start(task, "/repo");
  assert.deepEqual(factory.peer.calls.map((call) => call.method), ["initialize", "initialized", "thread/start", "turn/start"]);
  assert.equal(factory.peer.calls[2]?.params?.cwd, "/repo/.agentboard-task");
  assert.equal(factory.peer.calls[2]?.params?.sandbox, "workspace-write");
  const turnInput = factory.peer.calls[3]?.params?.input as Array<{ text: string }>;
  assert.match(turnInput[0]?.text ?? "", /Use Postgres/);
  assert.match(turnInput[0]?.text ?? "", /Keep the context small/);
  factory.peer.handler?.("turn/completed", { status: "completed" });
  assert.match(updates.at(-1) ?? "", /completed/);
});

test("adapter rejects unsupported Codex version before spawning app-server", async () => {
  const factory = new FakeFactory();
  const adapter = new CodexAppServerAdapter({ versionProbe: () => "unknown tool version", peerFactory: factory });
  await assert.rejects(adapter.start(task, "/repo"), /could not be identified/);
  assert.equal(factory.peer.calls.length, 0);
});

test("raw Codex output reaches the transcript sink only after explicit link", async () => {
  const factory = new FakeFactory();
  const transcript: string[] = [];
  const updates: Array<{ kind: string; text: string }> = [];
  const adapter = new CodexAppServerAdapter({
    versionProbe: () => "codex-cli 1.0",
    peerFactory: factory,
    onLinkedTranscript: (_task, _sessionId, text) => transcript.push(text),
    onUpdate: (_task, kind, text) => updates.push({ kind, text }),
  });
  await adapter.start(task, "/repo");
  factory.peer.handler?.("item/agentMessage/delta", { delta: "private output" });
  assert.deepEqual(transcript, []);
  assert.equal(updates.length, 0);
  factory.peer.handler?.("turn/started", {});
  factory.peer.handler?.("turn/plan/updated", {});
  factory.peer.handler?.("agent.permission_denied", {});
  assert.deepEqual(updates.map((item) => item.kind), ["agent.progress", "agent.progress", "agent.question"]);
  assert.ok(updates.every((item) => !item.text.includes("private output")));
  assert.equal(adapter.setSessionLinked(task.id, true), "thread-1");
  factory.peer.handler?.("item/agentMessage/delta", { delta: "shared output" });
  assert.deepEqual(transcript, ["shared output"]);
  factory.peer.handler?.("turn/completed", { status: "failed" });
  assert.equal(updates.at(-1)?.kind, "agent.blocker");
});
