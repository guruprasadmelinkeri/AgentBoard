import type { BridgeApi } from "./bridge-api.js";
import type { TaskOffer } from "./protocol.js";

export interface ProgressState {
  get<T>(key: string, defaultValue: T): T;
  update(key: string, value: unknown): Promise<void>;
}

export interface PendingProgress {
  eventId: string;
  task: Pick<TaskOffer, "id" | "projectId" | "title" | "goal" | "acceptanceCriteria" | "status" | "revision">;
  kind: "agent.progress" | "agent.question" | "agent.blocker";
  text: string;
}

const STORAGE_KEY = "agentboard.pendingProgress.v1";
const MAX_EVENTS = 500;
const MAX_TEXT = 2000;

/** Persists activity before upload, retains the same eventId on retries, and is bounded. */
export class ProgressOutbox {
  constructor(private readonly state: ProgressState, private readonly api: BridgeApi) {}

  async enqueue(task: TaskOffer, kind: PendingProgress["kind"], text: string): Promise<void> {
    const queue = [...this.state.get<PendingProgress[]>(STORAGE_KEY, [])];
    if (queue.length >= MAX_EVENTS) throw new Error("Progress queue is full; reconnect to flush queued updates");
    queue.push({
      eventId: crypto.randomUUID(),
      task: {
        id: task.id,
        projectId: task.projectId,
        title: task.title,
        goal: task.goal,
        acceptanceCriteria: task.acceptanceCriteria,
        status: task.status,
        revision: task.revision,
      },
      kind,
      text: text.slice(0, MAX_TEXT),
    });
    await this.state.update(STORAGE_KEY, queue);
    await this.flush();
  }

  async flush(): Promise<number> {
    let queue = [...this.state.get<PendingProgress[]>(STORAGE_KEY, [])];
    let sent = 0;
    while (queue.length) {
      const item = queue[0];
      try {
        await this.api.publishUpdate(item.task as TaskOffer, item.kind, item.text, item.eventId);
      } catch {
        break;
      }
      queue = queue.slice(1);
      await this.state.update(STORAGE_KEY, queue);
      sent += 1;
    }
    return sent;
  }

  pendingCount(): number {
    return this.state.get<PendingProgress[]>(STORAGE_KEY, []).length;
  }

  async discardTask(taskId: string): Promise<void> {
    const remaining = this.state.get<PendingProgress[]>(STORAGE_KEY, []).filter(
      (item) => item.task.id !== taskId,
    );
    await this.state.update(STORAGE_KEY, remaining);
  }
}
