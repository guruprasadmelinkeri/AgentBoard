import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { LocalOutbox, OutboxCapacityError } from "../src/outbox.ts";

test("outbox persists, deduplicates identical retries, and rejects conflicting IDs", async () => {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-bridge-"));
  try {
    const outbox = new LocalOutbox(join(directory, "outbox.json"));
    const event = LocalOutbox.event("project-1", "agent.progress", { summary: "working" });
    await outbox.enqueue(event);
    await outbox.enqueue(event);
    assert.deepEqual(await outbox.list(), [event]);
    await assert.rejects(
      outbox.enqueue({ ...event, payload: { summary: "different" } }),
      /different event content/,
    );
    const reopened = new LocalOutbox(join(directory, "outbox.json"));
    assert.deepEqual(await reopened.list(), [event]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("flush removes only events the server acknowledged and leaves failures queued", async () => {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-bridge-"));
  try {
    const outbox = new LocalOutbox(join(directory, "outbox.json"));
    const first = LocalOutbox.event("project-1", "agent.progress", { n: 1 });
    const second = LocalOutbox.event("project-1", "agent.progress", { n: 2 });
    await outbox.enqueue(first);
    await outbox.enqueue(second);
    await assert.rejects(
      outbox.flush({
        append: async ({ event }) => {
          if (event.eventId === second.eventId) throw new Error("offline");
          return {
            type: "activity.ack",
            eventId: event.eventId,
            cursor: "cursor-1",
            sequence: 1,
            duplicate: false,
          };
        },
      }),
      /offline/,
    );
    assert.deepEqual(await outbox.list(), [second]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("outbox applies configurable count and byte limits with observable metrics", async () => {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-bridge-"));
  try {
    const outbox = new LocalOutbox(join(directory, "outbox.json"), { maxEvents: 1, maxBytes: 10_000 });
    const first = LocalOutbox.event("project-1", "agent.progress", { n: 1 });
    const second = LocalOutbox.event("project-1", "agent.progress", { n: 2 });
    await outbox.enqueue(first);
    await assert.rejects(outbox.enqueue(second), OutboxCapacityError);
    assert.deepEqual(await outbox.list(), [first]);
    const metrics = await outbox.metrics();
    assert.equal(metrics.pendingEvents, 1);
    assert.ok(metrics.serializedBytes > 0);
    assert.equal(metrics.maxEvents, 1);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
