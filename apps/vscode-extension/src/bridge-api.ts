import type { ApprovalGateway, ApprovalReceipt, SessionLinkGateway, TaskExecutionState, TaskOffer } from "./protocol.js";

/** Small HTTP client for the existing bridge APIs and Module 9 approval endpoint. */
export class BridgeApi implements ApprovalGateway, SessionLinkGateway {
  constructor(
    private readonly apiBaseUrl: string,
    private readonly bridgeId: string,
    private readonly projectId: string,
    private readonly credential: string,
    private readonly fetcher: typeof fetch = fetch,
  ) {
    const url = new URL(apiBaseUrl);
    if (url.protocol !== "https:" && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
      throw new Error("AgentBoard API must use HTTPS outside localhost development");
    }
    if (!bridgeId || !projectId || !credential) throw new Error("bridge configuration is incomplete");
  }

  async listTasks(): Promise<TaskOffer[]> {
    const tasks = await this.request<TaskOffer[]>(`/bridges/${encodeURIComponent(this.bridgeId)}/tasks`);
    return tasks.filter((task) => task.projectId === this.projectId && task.status === "AwaitingApproval");
  }

  async recordApproval(task: TaskOffer): Promise<ApprovalReceipt> {
    if (task.projectId !== this.projectId) throw new Error("task belongs to a different project");
    const result = await this.request<{ id: string; revision: number; status: "InProgress" }>(
      `/bridges/${encodeURIComponent(this.bridgeId)}/tasks/${encodeURIComponent(task.id)}/approval`,
      { method: "POST", body: JSON.stringify({ taskRevision: task.revision }) },
    );
    return { taskId: result.id, revision: result.revision, status: result.status };
  }

  async getCurrentTask(taskId: string): Promise<TaskExecutionState> {
    return this.request<TaskExecutionState>(`/bridges/${encodeURIComponent(this.bridgeId)}/tasks/${encodeURIComponent(taskId)}`);
  }

  async publishUpdate(
    task: TaskOffer,
    kind: "agent.progress" | "agent.question" | "agent.blocker",
    text: string,
    eventId: string = crypto.randomUUID(),
  ): Promise<void> {
    if (task.projectId !== this.projectId) throw new Error("task belongs to a different project");
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/events`, {
      method: "POST",
      body: JSON.stringify({
        eventId,
        taskId: task.id,
        eventType: kind,
        payload: { summary: text.slice(0, 2000) },
      }),
    });
  }

  async linkSession(sessionId: string, taskId: string): Promise<void> {
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/sessions/link`, {
      method: "POST",
      body: JSON.stringify({ sessionId, taskId }),
    });
  }

  async unlinkSession(sessionId: string): Promise<void> {
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/sessions/unlink`, {
      method: "POST",
      body: JSON.stringify({ sessionId }),
    });
  }

  async reportStartFailure(taskId: string, taskRevision: number, summary: string): Promise<void> {
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/tasks/${encodeURIComponent(taskId)}/execution-start-failed`, {
      method: "POST",
      body: JSON.stringify({ taskRevision, summary: summary.slice(0, 2000) }),
    });
  }

  async uploadTranscript(sessionId: string, taskId: string, text: string, eventId: string = crypto.randomUUID()): Promise<void> {
    const content = Buffer.from(text, "utf8");
    if (content.byteLength > 5 * 1024 * 1024) throw new Error("Transcript chunk exceeds the 5 MB upload limit");
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/artifacts`, {
      method: "POST",
      body: JSON.stringify({
        eventId,
        artifactType: "transcript",
        contentType: "text/plain",
        contentBase64: content.toString("base64"),
        sessionId,
        taskId,
      }),
    });
  }

  private async request<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
    const response = await this.fetcher(`${this.apiBaseUrl.replace(/\/$/, "")}${path}`, {
      ...init,
      headers: {
        Authorization: `Bearer ${this.credential}`,
        "Content-Type": "application/json",
        ...init.headers,
      },
    });
    if (!response.ok) throw new Error(`AgentBoard request failed with HTTP ${response.status}`);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }
}
