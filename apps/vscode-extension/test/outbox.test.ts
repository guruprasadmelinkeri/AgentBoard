import assert from "node:assert/strict";
import test from "node:test";
import { ProgressOutbox, type ProgressState } from "../src/progress-outbox.js";
import { TranscriptOutbox, TranscriptQueueCapacityError } from "../src/transcript-outbox.js";
import type { TaskOffer } from "../src/protocol.js";

class MemoryState implements ProgressState {
  private values = new Map<string, unknown>();
  get<T>(key: string, fallback: T): T { return (this.values.get(key) as T | undefined) ?? fallback; }
  async update(key: string, value: unknown): Promise<void> { this.values.set(key, value); }
}

const task: TaskOffer = {
  id: "task-1", projectId: "project-1", ownerId: "owner-1", title: "Build", goal: "Build it", acceptanceCriteria: "Done",
  status: "InProgress", revision: 8,
};

test("progress outbox persists before upload and reuses stable IDs after retry", async () => {
  const state = new MemoryState();
  const ids: string[] = [];
  let online = false;
  const api = { async publishUpdate(_task: TaskOffer, _kind: string, _text: string, eventId: string) {
    ids.push(eventId);
    if (!online) throw new Error("offline");
  } };
  const outbox = new ProgressOutbox(state, api as never);
  await outbox.enqueue(task, "agent.progress", "working");
  assert.equal(outbox.pendingCount(), 1);
  online = true;
  await outbox.flush();
  assert.equal(outbox.pendingCount(), 0);
  assert.equal(ids[0], ids[1]);
});

test("transcript outbox stores only supplied linked text and retries stably", async () => {
  const state = new MemoryState();
  const calls: Array<{ sessionId: string; taskId: string; text: string; id: string }> = [];
  let online = false;
  const uploader = { async uploadTranscript(sessionId: string, taskId: string, text: string, id: string) {
    calls.push({ sessionId, taskId, text, id });
    if (!online) throw new Error("offline");
  } };
  const outbox = new TranscriptOutbox(state, uploader);
  await outbox.enqueue(task, "session-1", "linked only");
  assert.equal(outbox.pendingCount(), 1);
  online = true;
  await outbox.flush();
  assert.equal(outbox.pendingCount(), 0);
  assert.equal(calls[0]?.id, calls[1]?.id);
  assert.equal(calls[0]?.text, "linked only");
});

test("transcript capacity raises a typed error and preserves already queued content", async () => {
  const state = new MemoryState();
  let online = false;
  const uploader = { async uploadTranscript() { if (!online) throw new Error("offline"); } };
  const outbox = new TranscriptOutbox(state, uploader);
  for (let index = 0; index < 100; index += 1) {
    await outbox.enqueue(task, "session-capacity", `linked fragment ${index}`);
  }
  await assert.rejects(
    outbox.enqueue(task, "session-capacity", "overflow fragment"),
    TranscriptQueueCapacityError,
  );
  assert.equal(outbox.pendingCount(), 100);
  online = true;
  await outbox.flush();
  assert.equal(outbox.pendingCount(), 0);
});
