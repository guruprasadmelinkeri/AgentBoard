import assert from "node:assert/strict";
import test from "node:test";
import { TaskApprovalController } from "../src/approval.js";
import { DefinitiveLocalStartFailure } from "../src/approval.js";
import type { AgentAdapter, ApprovalGateway, ApprovalReceipt, TaskOffer } from "../src/protocol.js";

const task: TaskOffer = {
  id: "task-1", projectId: "project-1", ownerId: "owner-1", title: "Implement a feature", goal: "Do the work",
  acceptanceCriteria: "Tests pass", status: "AwaitingApproval", revision: 7,
};

test("agent starts only after matching server approval", async () => {
  const order: string[] = [];
  const gateway: ApprovalGateway = {
    async listTasks() { return [task]; },
    async recordApproval(value): Promise<ApprovalReceipt> {
      order.push(`approve:${value.revision}`);
      return { taskId: value.id, revision: value.revision + 1, status: "InProgress" };
    },
    async publishUpdate() {},
  };
  const adapter: AgentAdapter = {
    async start() { order.push("start"); },
    async stop() {},
  };
  await new TaskApprovalController(gateway, adapter).approveAndStart(task, "/repo");
  assert.deepEqual(order, ["approve:7", "start"]);
});

test("agent does not start when server rejects or returns stale approval", async () => {
  let started = false;
  const adapter: AgentAdapter = { async start() { started = true; }, async stop() {} };
  const gateway: ApprovalGateway = {
    async listTasks() { return []; },
    async recordApproval() { return { taskId: task.id, revision: 7, status: "InProgress" }; },
    async publishUpdate() {},
  };
  await assert.rejects(new TaskApprovalController(gateway, adapter).approveAndStart(task, "/repo"));
  assert.equal(started, false);
});

test("definitive pre-turn failure requeues using the post-approval revision", async () => {
  const reported: Array<[string, number, string]> = [];
  const gateway: ApprovalGateway = {
    async listTasks() { return []; },
    async recordApproval(value) { return { taskId: value.id, revision: value.revision + 1, status: "InProgress" }; },
    async publishUpdate() {},
    async reportStartFailure(id, revision, summary) { reported.push([id, revision, summary]); },
  };
  const adapter: AgentAdapter = {
    async start() { throw new DefinitiveLocalStartFailure("codex unavailable"); },
    async stop() {},
  };
  await assert.rejects(new TaskApprovalController(gateway, adapter).approveAndStart(task, "/repo"));
  assert.equal(reported[0]?.[1], task.revision + 1);
});
