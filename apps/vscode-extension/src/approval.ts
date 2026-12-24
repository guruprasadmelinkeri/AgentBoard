import type { AgentAdapter, ApprovalGateway, TaskOffer } from "./protocol.js";

export class DefinitiveLocalStartFailure extends Error {}

/** Server approval is the gate: no local agent call occurs until the receipt matches. */
export class TaskApprovalController {
  constructor(private readonly gateway: ApprovalGateway, private readonly adapter: AgentAdapter) {}

  async approveAndStart(task: TaskOffer, workspaceRoot: string): Promise<void> {
    if (task.status !== "AwaitingApproval") throw new Error("task is not awaiting approval");
    if (!workspaceRoot) throw new Error("open the configured repository workspace first");

    const receipt = await this.gateway.recordApproval(task);
    if (
      receipt.taskId !== task.id ||
      receipt.revision !== task.revision + 1 ||
      receipt.status !== "InProgress"
    ) {
      throw new Error("server approval did not match the current task revision");
    }
    const approvedTask = { ...task, revision: receipt.revision, status: receipt.status };
    try {
      await this.adapter.start(approvedTask, workspaceRoot);
    } catch (error) {
      if (error instanceof DefinitiveLocalStartFailure && this.gateway.reportStartFailure) {
        await this.gateway.reportStartFailure(task.id, receipt.revision, "Local Codex startup failed before a turn began.");
      } else {
        await this.gateway.publishUpdate(approvedTask, "agent.blocker", "Codex startup outcome is uncertain. The task remains In Progress for human review.");
      }
      throw error;
    }
  }
}
