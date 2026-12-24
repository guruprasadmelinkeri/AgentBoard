import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import { execFileSync } from "node:child_process";
import { DefinitiveLocalStartFailure } from "./approval.js";
import type { AgentAdapter, TaskExecutionState, TaskOffer } from "./protocol.js";

type Json = Record<string, unknown>;
type NotificationHandler = (method: string, params: Json) => void;

export interface RpcPeer {
  request<T = Json>(method: string, params?: Json): Promise<T>;
  notify(method: string, params?: Json): void;
  onNotification(handler: NotificationHandler): void;
  close(): Promise<void>;
}

export interface RpcPeerFactory {
  create(onNotification: NotificationHandler): RpcPeer;
}

class ProcessRpcPeer implements RpcPeer {
  private nextId = 1;
  private readonly pending = new Map<number, { resolve: (value: unknown) => void; reject: (reason: Error) => void }>();
  private handler: NotificationHandler;
  private readonly lines;

  constructor(private readonly child: ChildProcessWithoutNullStreams, handler: NotificationHandler) {
    this.handler = handler;
    this.lines = createInterface({ input: child.stdout });
    // Drain diagnostics so a full stderr pipe cannot stall the JSON-RPC process.
    child.stderr.resume();
    this.lines.on("line", (line: string) => this.receive(line));
    child.on("error", (error) => this.failAll(error));
    child.on("exit", (code, signal) => this.failAll(new Error(`Codex app-server exited (${code ?? signal})`)));
  }

  onNotification(handler: NotificationHandler): void { this.handler = handler; }

  request<T = Json>(method: string, params: Json = {}): Promise<T> {
    const id = this.nextId++;
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: (value) => resolve(value as T), reject });
      this.write({ jsonrpc: "2.0", id, method, params });
    });
  }

  notify(method: string, params: Json = {}): void {
    this.write({ jsonrpc: "2.0", method, params });
  }

  async close(): Promise<void> {
    this.lines.close();
    if (this.child.exitCode !== null || this.child.killed) return;
    this.child.kill();
  }

  private write(message: Json): void {
    if (!this.child.stdin.writable) throw new Error("Codex app-server input is closed");
    this.child.stdin.write(`${JSON.stringify(message)}\n`);
  }

  private receive(line: string): void {
    let message: Json;
    try { message = JSON.parse(line) as Json; } catch { return; }
    if (typeof message.id === "number" && ("result" in message || "error" in message)) {
      const pending = this.pending.get(message.id);
      if (!pending) return;
      this.pending.delete(message.id);
      if (message.error) pending.reject(new Error("Codex app-server request failed"));
      else pending.resolve(message.result);
      return;
    }
    if (typeof message.method !== "string") return;
    const params = (message.params && typeof message.params === "object" ? message.params : {}) as Json;
    if (typeof message.id === "number") {
      // Never grant additional Codex tool access from this product surface.
      const isApproval = message.method.endsWith("/requestApproval");
      this.write(isApproval
        ? { jsonrpc: "2.0", id: message.id, result: { decision: "decline" } }
        : { jsonrpc: "2.0", id: message.id, error: { code: -32601, message: "Unsupported request" } });
      this.handler("agent.permission_denied", { method: message.method, ...params });
      return;
    }
    this.handler(message.method, params);
  }

  private failAll(error: Error): void {
    for (const request of this.pending.values()) request.reject(error);
    this.pending.clear();
  }
}

class ProcessRpcFactory implements RpcPeerFactory {
  constructor(private readonly executable: string) {}
  create(handler: NotificationHandler): RpcPeer {
    const child = spawn(this.executable, ["app-server"], {
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });
    return new ProcessRpcPeer(child, handler);
  }
}

export interface CodexAdapterOptions {
  executable?: string;
  versionProbe?: (executable: string) => string;
  peerFactory?: RpcPeerFactory;
  onUpdate?: (task: TaskOffer, kind: "agent.progress" | "agent.question" | "agent.blocker", text: string) => void;
  onLinkedTranscript?: (task: TaskOffer, sessionId: string, text: string) => void;
  getCurrentTask?: (taskId: string) => Promise<TaskExecutionState>;
  onRunInvalidated?: (task: TaskOffer, preserveWorktree: boolean) => void;
  resolveWorkspaceRoot?: (task: TaskOffer, configuredRoot: string) => Promise<string>;
}

interface RunState { peer: RpcPeer; threadId: string; turnId?: string; linked: boolean; task: TaskOffer; monitor?: ReturnType<typeof setInterval> }

/** Codex app-server JSON-RPC adapter. Local app-server auth stays on this computer. */
export class CodexAppServerAdapter implements AgentAdapter {
  private readonly runs = new Map<string, RunState>();
  private readonly executable: string;
  private readonly peerFactory: RpcPeerFactory;
  private readonly versionProbe: (executable: string) => string;

  constructor(private readonly options: CodexAdapterOptions = {}) {
    this.executable = options.executable ?? "codex";
    this.peerFactory = options.peerFactory ?? new ProcessRpcFactory(this.executable);
    this.versionProbe = options.versionProbe ?? ((executable) => execFileSync(executable, ["--version"], { encoding: "utf8", timeout: 5000 }).trim());
  }

  async start(task: TaskOffer, workspaceRoot: string): Promise<void> {
    if (this.runs.has(task.id)) throw new Error("Codex is already running for this task");
    if (!workspaceRoot) throw new Error("workspace root is required");
    await this.assertCurrentTask(task);
    let version: string;
    try { version = this.versionProbe(this.executable); }
    catch { throw new DefinitiveLocalStartFailure("Codex CLI could not be started or version-probed"); }
    if (!version.toLowerCase().includes("codex")) throw new DefinitiveLocalStartFailure("Codex CLI could not be identified");

    let executionRoot = workspaceRoot;
    try {
      if (this.options.resolveWorkspaceRoot) executionRoot = await this.options.resolveWorkspaceRoot(task, workspaceRoot);
    } catch {
      throw new DefinitiveLocalStartFailure("Unable to prepare the isolated task worktree.");
    }

    let peer: RpcPeer;
    try { peer = this.peerFactory.create((method, params) => this.onMessage(task, method, params)); }
    catch { throw new DefinitiveLocalStartFailure("Codex app-server process could not be started"); }
    let turnStartSent = false;
    try {
      await peer.request("initialize", {
        clientInfo: { name: "agentboard_vscode", title: "AgentBoard VS Code", version: "0.1.0" },
        capabilities: { experimentalApi: true },
      });
      peer.notify("initialized");
      const thread = await peer.request<Json>("thread/start", {
        cwd: executionRoot,
        approvalPolicy: "on-request",
        sandbox: "workspace-write",
      });
      const threadId = this.stringAt(thread, ["thread", "id"]) ?? this.stringAt(thread, ["id"]);
      if (!threadId) throw new Error("Codex app-server did not return a thread ID");
      await this.assertCurrentTask(task);
      this.runs.set(task.id, { peer, threadId, linked: false, task });
      // Failure here is ambiguous: the server may have accepted the turn before the
      // transport failed, so leave the task InProgress and report a blocker.
      turnStartSent = true;
      const turn = await peer.request<Json>("turn/start", {
        threadId,
        input: [{ type: "text", text: this.taskPrompt(task) }],
      });
      const run = this.runs.get(task.id);
      if (run) run.turnId = this.stringAt(turn, ["turn", "id"]) ?? this.stringAt(turn, ["id"]);
      if (run && this.options.getCurrentTask) {
        run.monitor = setInterval(() => { void this.revalidateRun(task.id); }, 10000);
      }
    } catch (error) {
      await peer.close();
      this.runs.delete(task.id);
      if (!turnStartSent) {
        throw new DefinitiveLocalStartFailure(error instanceof Error ? error.message : "Codex app-server failed before starting a turn");
      }
      throw error;
    }
  }

  async stop(taskId: string): Promise<void> {
    const run = this.runs.get(taskId);
    if (!run) return;
    if (run.monitor) clearInterval(run.monitor);
    if (run.turnId) {
      try { await run.peer.request("turn/interrupt", { threadId: run.threadId, turnId: run.turnId }); }
      catch { /* process shutdown below remains the cancellation boundary */ }
    }
    await run.peer.close();
    // Retain the thread ID for the explicit session-link command after a local stop.
    run.linked = false;
  }

  activeSessions(): Array<{ taskId: string; sessionId: string; title: string }> {
    return [...this.runs].map(([taskId, run]) => ({
      taskId,
      sessionId: run.threadId,
      title: run.task.title,
    }));
  }

  activeTasks(): TaskOffer[] { return [...this.runs.values()].map((run) => run.task); }

  setSessionLinked(taskId: string, linked: boolean): string {
    const run = this.runs.get(taskId);
    if (!run) throw new Error("Codex session is no longer active");
    run.linked = linked;
    return run.threadId;
  }

  isSessionLinked(taskId: string): boolean {
    return this.runs.get(taskId)?.linked ?? false;
  }

  private onMessage(task: TaskOffer, method: string, params: Json): void {
    if (method === "agent.permission_denied") {
      this.options.onUpdate?.(task, "agent.question", "Codex requested additional local permission; AgentBoard declined it. Review in Codex to continue.");
      return;
    }
    if (method === "turn/started") {
      this.options.onUpdate?.(task, "agent.progress", "Codex started the approved task.");
    } else if (method === "turn/plan/updated") {
      this.options.onUpdate?.(task, "agent.progress", "Codex updated its execution plan.");
    } else if (method === "item/agentMessage/delta") {
      const delta = typeof params.delta === "string" ? params.delta : "";
      if (delta) {
        const run = this.runs.get(task.id);
        // Raw assistant output is transcript material: only pass it to a linked-session sink.
        if (run?.linked) this.options.onLinkedTranscript?.(task, run.threadId, delta);
      }
    } else if (method === "turn/completed") {
      this.options.onUpdate?.(task, params.status === "completed" ? "agent.progress" : "agent.blocker", `Codex turn ${String(params.status ?? "finished")}.`);
      const run = this.runs.get(task.id);
      if (run) void run.peer.close();
      if (run?.monitor) clearInterval(run.monitor);
    }
  }

  private async assertCurrentTask(task: TaskOffer): Promise<void> {
    if (!this.options.getCurrentTask) return;
    let current: TaskExecutionState;
    try { current = await this.options.getCurrentTask(task.id); }
    catch { throw new DefinitiveLocalStartFailure("Unable to revalidate the approved task before starting Codex."); }
    if (current.id !== task.id || current.projectId !== task.projectId || current.status !== "InProgress" || current.revision !== task.revision || (task.ownerId && current.ownerId !== task.ownerId)) {
      throw new DefinitiveLocalStartFailure("Task changed after approval; Codex was not started.");
    }
  }

  private async revalidateRun(taskId: string): Promise<void> {
    const run = this.runs.get(taskId);
    if (!run || !this.options.getCurrentTask) return;
    let preserveWorktree = true;
    try {
      const current = await this.options.getCurrentTask(taskId);
      if (current.projectId === run.task.projectId && current.status === "InProgress" && current.revision === run.task.revision && (!run.task.ownerId || current.ownerId === run.task.ownerId)) return;
      preserveWorktree = current.projectId === run.task.projectId && current.ownerId === run.task.ownerId && ["InProgress", "Review"].includes(current.status);
    } catch {
      // Keep saved worktree metadata on a temporary outage; publication rechecks the server.
    }
    if (run.monitor) clearInterval(run.monitor);
    run.monitor = undefined;
    this.options.onRunInvalidated?.(run.task, preserveWorktree);
    await this.stop(taskId);
  }

  private taskPrompt(task: TaskOffer): string {
    const decisions = (task.decisions ?? []).slice(0, 10).map((item) =>
      `- ${item.title}: ${item.decision}${item.rationale ? ` (rationale: ${item.rationale})` : ""}`,
    );
    const threads = (task.threads ?? []).slice(0, 5).map((thread) => {
      const messages = thread.messages.slice(-5).map((message) => `  - ${message.body.slice(0, 2000)}`);
      return `- ${thread.title}\n${messages.join("\n")}`;
    });
    return [
      `AgentBoard task: ${task.title}`,
      `Goal and scope:\n${task.goal}`,
      `Acceptance criteria:\n${task.acceptanceCriteria}`,
      `Selected decisions:\n${decisions.length ? decisions.join("\n") : "None"}`,
      `Selected discussion context:\n${threads.length ? threads.join("\n") : "None"}`,
      "Work only in the current workspace. Provide concise structured progress updates, ask a question when blocked, and do not include hidden reasoning in updates.",
    ].join("\n\n");
  }

  private stringAt(value: Json, path: string[]): string | undefined {
    let current: unknown = value;
    for (const key of path) current = current && typeof current === "object" ? (current as Json)[key] : undefined;
    return typeof current === "string" ? current : undefined;
  }
}
