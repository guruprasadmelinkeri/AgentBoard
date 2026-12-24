import * as vscode from "vscode";
import { realpathSync } from "node:fs";
import { resolve } from "node:path";
import { homedir } from "node:os";
import { join } from "node:path";
import { LocalOutbox } from "@agentboard/local-bridge/outbox";
import { HttpBridgeTransport } from "@agentboard/local-bridge/http-transport";
import { RepositoryObserver } from "@agentboard/local-bridge/repository-observer";
import { TaskWorktreeManager, type TaskExecutionTarget } from "@agentboard/local-bridge/task-worktrees";
import { TaskApprovalController } from "./approval.js";
import { BridgeApi } from "./bridge-api.js";
import { CodexAppServerAdapter } from "./codex-app-server.js";
import { ProgressOutbox } from "./progress-outbox.js";
import { TranscriptOutbox, TranscriptQueueCapacityError } from "./transcript-outbox.js";
import type { ApprovalGateway, TaskOffer } from "./protocol.js";

const CREDENTIAL_KEY = "agentboard.bridgeCredential";
const CONFIG_KEY = "agentboard.bridgeConfig";
const ROOT_KEY = "agentboard.configuredRoot";
const TASK_TARGETS_KEY = "agentboard.taskWorktreeTargets.v1";
let extensionContext: vscode.ExtensionContext | undefined;
const taskWorktrees = new Map<string, TaskWorktreeManager>();
const taskTargets = new Map<string, TaskExecutionTarget>();
const taskGateways = new Map<string, BridgeApi>();
const taskOutboxes = new Map<string, ProgressOutbox>();
const taskTranscriptOutboxes = new Map<string, TranscriptOutbox>();
let observerRuntime: { observers: Map<string, RepositoryObserver>; outbox: LocalOutbox; transport: HttpBridgeTransport; timer: ReturnType<typeof setInterval> } | undefined;
let transcriptCapacityWarningShown = false;
const codexAdapter = new CodexAppServerAdapter({
  onUpdate: (task, kind, text) => {
    void (taskOutboxes.get(task.id) ?? taskOutboxes.get("__pending__"))?.enqueue(task, kind, text).catch(() => undefined);
  },
  onLinkedTranscript: (task, sessionId, text) => {
    void (taskTranscriptOutboxes.get(task.id) ?? taskTranscriptOutboxes.get("__pending__"))?.enqueue(task, sessionId, text).catch((error) => {
      if (!(error instanceof TranscriptQueueCapacityError) || transcriptCapacityWarningShown) return;
      transcriptCapacityWarningShown = true;
      void vscode.window.showWarningMessage("AgentBoard transcript storage is full. New linked output is not being queued; reconnect to upload pending transcript data.");
      const progressOutbox = taskOutboxes.get(task.id) ?? taskOutboxes.get("__pending__");
      if (progressOutbox) void progressOutbox.enqueue(task, "agent.blocker", "Linked transcript queue reached its local capacity; new transcript output may not be captured until uploads recover.").catch(() => undefined);
    });
  },
  getCurrentTask: async (taskId) => {
    const gateway = taskGateways.get(taskId);
    if (!gateway) throw new Error("bridge is not configured for task revalidation");
    return gateway.getCurrentTask(taskId);
  },
  onRunInvalidated: (task, preserveWorktree) => {
    if (!preserveWorktree) void (taskOutboxes.get(task.id) ?? taskOutboxes.get("__pending__"))?.discardTask(task.id);
    taskGateways.delete(task.id);
    taskOutboxes.delete(task.id);
    taskTranscriptOutboxes.delete(task.id);
    if (!preserveWorktree) {
      taskWorktrees.delete(task.id);
      taskTargets.delete(task.id);
      if (extensionContext) void extensionContext.globalState.update(TASK_TARGETS_KEY, [...taskTargets.values()]);
    }
    void vscode.window.showErrorMessage(`Stopped Codex for “${task.title}” because its owner, status, revision, or server connection changed.`);
  },
  resolveWorkspaceRoot: async (task, configuredRoot) => {
    const manager = taskWorktrees.get(task.id);
    if (!manager || !task.ownerId) throw new Error("Task worktree manager is not configured for this owner.");
    const target = { id: task.id, projectId: task.projectId, ownerId: task.ownerId, revision: task.revision };
    taskTargets.set(task.id, target);
    if (extensionContext) await extensionContext.globalState.update(TASK_TARGETS_KEY, [...taskTargets.values()]);
    const worktree = await manager.ensureTaskWorktree(target);
    if (realpathSync(worktree.root) === realpathSync(configuredRoot)) throw new Error("task worktree must be separate from the configured repository root");
    await ensureObserverRoot(task.projectId, worktree.root);
    return worktree.root;
  },
});

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  extensionContext = context;
  for (const target of context.globalState.get<TaskExecutionTarget[]>(TASK_TARGETS_KEY, [])) {
    taskTargets.set(target.id, target);
  }
  const status = vscode.window.createStatusBarItem();
  status.text = "$(organization) AgentBoard";
  status.command = "agentboard.reviewTasks";
  status.show();
  context.subscriptions.push(status);
  const retryTimer = setInterval(() => {
    for (const outbox of new Set(taskOutboxes.values())) void outbox.flush();
    for (const outbox of new Set(taskTranscriptOutboxes.values())) {
      void outbox.flush().then(() => { if (outbox.hasCapacity()) transcriptCapacityWarningShown = false; });
    }
  }, 15000);
  context.subscriptions.push({ dispose: () => clearInterval(retryTimer) });
  context.subscriptions.push({ dispose: () => { void stopObserver(); } });

  context.subscriptions.push(vscode.commands.registerCommand("agentboard.configureBridge", () => configure(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.showStatus", () => showStatus(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.reviewTasks", () => review(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.approveTask", (task: TaskOffer) => approve(context, task)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.linkSession", () => linkSession(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.unlinkSession", () => unlinkSession(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.publishTaskBranch", () => publishTaskBranch(context)));
  context.subscriptions.push(vscode.commands.registerCommand("agentboard.unlinkBridge", () => unlinkBridge(context)));
  try { await startObserver(context); } catch { /* pairing may not exist yet */ }
}

export function deactivate(): void { void stopObserver(); }

async function configure(context: vscode.ExtensionContext): Promise<void> {
  const rawPairing = await vscode.window.showInputBox({
    prompt: "Paste the one-time pairing JSON copied from the AgentBoard project board",
    password: true,
  });
  if (!rawPairing?.trim()) return;
  let pairing: { apiBaseUrl?: string; bridgeId?: string; projectId?: string; credential?: string };
  try { pairing = JSON.parse(rawPairing) as typeof pairing; }
  catch {
    await vscode.window.showErrorMessage("Pairing data must be valid JSON copied from the project board.");
    return;
  }
  if (!pairing.apiBaseUrl || !pairing.bridgeId || !pairing.projectId || !pairing.credential) {
    await vscode.window.showErrorMessage("Pairing JSON is missing API URL, project, bridge, or credential.");
    return;
  }
  const defaultRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? "";
  const configuredRoot = await vscode.window.showInputBox({ prompt: "Absolute path to the linked local repository root", value: defaultRoot });
  if (!configuredRoot?.trim()) return;
  // Keep all copied pairing values in SecretStorage, never workspace settings.
  await context.secrets.store(CONFIG_KEY, JSON.stringify({
    apiBaseUrl: pairing.apiBaseUrl,
    bridgeId: pairing.bridgeId,
    projectId: pairing.projectId,
  }));
  await context.secrets.store(CREDENTIAL_KEY, pairing.credential);
  await context.globalState.update(ROOT_KEY, resolve(configuredRoot.trim()));
  try { await startObserver(context); }
  catch (error) { await vscode.window.showErrorMessage(`Pairing was saved, but repository sharing could not start: ${errorMessage(error)}`); }
  await vscode.window.showInformationMessage("AgentBoard bridge configured. The credential is stored in VS Code SecretStorage.");
}

async function showStatus(context: vscode.ExtensionContext): Promise<void> {
  try {
    const gateway = await createGateway(context);
    const progressOutbox = new ProgressOutbox(context.globalState, gateway);
    taskOutboxes.set("__pending__", progressOutbox);
    taskTranscriptOutboxes.set("__pending__", new TranscriptOutbox(context.globalState, gateway));
    await progressOutbox.flush();
    await taskTranscriptOutboxes.get("__pending__")?.flush();
    const tasks = await gateway.listTasks();
    await vscode.window.showInformationMessage(`AgentBoard connected. ${tasks.length} task(s) await approval.`);
  } catch (error) {
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function review(context: vscode.ExtensionContext): Promise<void> {
  try {
    const gateway = await createGateway(context);
    const tasks = await gateway.listTasks();
    if (!tasks.length) {
      await vscode.window.showInformationMessage("No tasks are awaiting your approval.");
      return;
    }
    const selected = await vscode.window.showQuickPick(tasks.map((task) => ({
      label: task.title,
      description: `${task.status} · revision ${task.revision}`,
      detail: `${task.goal}\n\nAcceptance: ${task.acceptanceCriteria}`,
      task,
    })), { placeHolder: "Select a task to review and approve" });
    if (selected) await approve(context, selected.task);
  } catch (error) {
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function approve(context: vscode.ExtensionContext, task: TaskOffer): Promise<void> {
  if (!task) return;
  const choice = await vscode.window.showInformationMessage(
    `Approve “${task.title}” at revision ${task.revision} and start Codex in an isolated task worktree under the linked repository?`,
    { modal: true },
    "Approve and start",
  );
  if (choice !== "Approve and start") return;
  const workspaceRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!workspaceRoot) {
    await vscode.window.showErrorMessage("Open the linked repository folder in VS Code before starting a task.");
    return;
  }
  const configuredRoot = context.globalState.get<string>(ROOT_KEY, "");
  try {
    if (!configuredRoot || realpathSync(configuredRoot) !== realpathSync(workspaceRoot)) {
      await vscode.window.showErrorMessage("The open VS Code folder must match the configured AgentBoard repository root.");
      return;
    }
  } catch {
    await vscode.window.showErrorMessage("The configured repository root is unavailable.");
    return;
  }
  try {
    const gateway = await createGateway(context);
    if (!task.ownerId) throw new Error("Assign an individual owner before starting this task.");
    const manager = await createWorktreeManager(context, task.projectId, task.ownerId);
    await manager.initialize();
    taskWorktrees.set(task.id, manager);
    taskGateways.set(task.id, gateway);
    const progressOutbox = new ProgressOutbox(context.globalState, gateway);
    taskOutboxes.set(task.id, progressOutbox);
    taskOutboxes.set("__pending__", progressOutbox);
    taskTranscriptOutboxes.set(task.id, new TranscriptOutbox(context.globalState, gateway));
    taskTranscriptOutboxes.set("__pending__", taskTranscriptOutboxes.get(task.id)!);
    const approvalGateway: ApprovalGateway = {
      listTasks: () => gateway.listTasks(),
      recordApproval: (offer) => gateway.recordApproval(offer),
      publishUpdate: (offer, kind, text) => progressOutbox.enqueue(offer, kind, text),
      reportStartFailure: (taskId, revision, summary) => gateway.reportStartFailure(taskId, revision, summary),
    };
    await new TaskApprovalController(approvalGateway, codexAdapter).approveAndStart(task, workspaceRoot);
    await vscode.window.showInformationMessage(`Approval recorded. Codex started task “${task.title}”.`);
  } catch (error) {
    taskGateways.delete(task.id);
    taskOutboxes.delete(task.id);
    taskTranscriptOutboxes.delete(task.id);
    taskWorktrees.delete(task.id);
    taskTargets.delete(task.id);
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function linkSession(context: vscode.ExtensionContext): Promise<void> {
  const sessions = codexAdapter.activeSessions();
  if (!sessions.length) {
    await vscode.window.showInformationMessage("No active AgentBoard Codex session is available to link.");
    return;
  }
  const selected = await vscode.window.showQuickPick(sessions.map((session) => ({
    label: session.title,
    description: `Session ${session.sessionId}`,
    session,
  })), { placeHolder: "Select the Codex session to share with the project" });
  if (!selected) return;
  try {
    const gateway = await createGateway(context);
    await gateway.linkSession(selected.session.sessionId, selected.session.taskId);
    codexAdapter.setSessionLinked(selected.session.taskId, true);
    await vscode.window.showInformationMessage("Session link recorded. New Codex assistant output will now upload to the project as transcript artifacts until you unlink the session.");
  } catch (error) {
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function unlinkSession(context: vscode.ExtensionContext): Promise<void> {
  const sessions = codexAdapter.activeSessions();
  const linked = sessions.filter((session) => codexAdapter.isSessionLinked(session.taskId));
  if (!linked.length) {
    await vscode.window.showInformationMessage("No active AgentBoard sessions are linked.");
    return;
  }
  const selected = await vscode.window.showQuickPick(linked.map((session) => ({
    label: session.title,
    description: `Session ${session.sessionId}`,
    session,
  })), { placeHolder: "Select the session to unlink" });
  if (!selected) return;
  try {
    const gateway = await createGateway(context);
    await gateway.unlinkSession(selected.session.sessionId);
    codexAdapter.setSessionLinked(selected.session.taskId, false);
    await taskTranscriptOutboxes.get(selected.session.taskId)?.discardSession(selected.session.sessionId);
    await vscode.window.showInformationMessage("Session unlinked.");
  } catch (error) {
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function publishTaskBranch(context: vscode.ExtensionContext): Promise<void> {
  const tasks = codexAdapter.activeTasks();
  const targets = [...taskTargets.values()];
  if (!tasks.length && !targets.length) {
    await vscode.window.showInformationMessage("No AgentBoard task worktree is available to publish.");
    return;
  }
  const selected = await vscode.window.showQuickPick((tasks.length ? tasks.map((task) => ({
    label: task.title,
    description: `${task.status} · revision ${task.revision}`,
    taskId: task.id,
  })) : targets.map((target) => ({
    label: `Task ${target.id}`,
    description: `Saved worktree revision ${target.revision}`,
    taskId: target.id,
  }))), {
    placeHolder: "Choose the task branch to review",
  });
  if (!selected) return;
  const taskId = selected.taskId;
  try {
    const target = taskTargets.get(taskId);
    if (!target) throw new Error("Saved task worktree metadata was not found.");
    let manager = taskWorktrees.get(taskId);
    if (!manager) {
      manager = await createWorktreeManager(context, target.projectId, target.ownerId);
      await manager.initialize();
      taskWorktrees.set(taskId, manager);
    }
    const gateway = await createGateway(context);
    const current = await gateway.getCurrentTask(taskId);
    if (current.ownerId !== target.ownerId || !["InProgress", "Review"].includes(current.status)) {
      throw new Error("Only the current task owner can publish an In Progress or Review task.");
    }
    const preparation = await manager.preparePublish(target);
    const files = preparation.files.map((file) => `${file.status} ${file.path}`).join("\n");
    const choice = await vscode.window.showInformationMessage(
      `Task branch: ${preparation.branch}\nChanged files:\n${files}\n\nDiff summary:\n${preparation.diffStat || "No tracked diff summary"}\n\nConfirm to commit and push only this task branch.`,
      { modal: true },
      "Commit and push task branch",
    );
    if (choice !== "Commit and push task branch") return;
    const result = await manager.confirmPublish(target, preparation.confirmationToken);
    await vscode.window.showInformationMessage(`Pushed ${result.branch} (${result.commit.slice(0, 12)}). Create the pull request from the project board.`);
  } catch (error) {
    await vscode.window.showErrorMessage(errorMessage(error));
  }
}

async function unlinkBridge(context: vscode.ExtensionContext): Promise<void> {
  const choice = await vscode.window.showInformationMessage(
    "Stop repository sharing and remove this bridge credential from VS Code?",
    { modal: true },
    "Unlink bridge",
  );
  if (choice !== "Unlink bridge") return;
  await stopObserver();
  for (const task of codexAdapter.activeTasks()) {
    const session = codexAdapter.activeSessions().find((item) => item.taskId === task.id);
    if (session && codexAdapter.isSessionLinked(task.id)) {
      try { await (await createGateway(context)).unlinkSession(session.sessionId); } catch { /* local unlink still stops capture */ }
      await taskTranscriptOutboxes.get(task.id)?.discardSession(session.sessionId);
    }
    await codexAdapter.stop(task.id);
  }
  await context.secrets.delete(CREDENTIAL_KEY);
  await context.secrets.delete(CONFIG_KEY);
  await context.globalState.update(ROOT_KEY, "");
  taskTargets.clear();
  await context.globalState.update(TASK_TARGETS_KEY, []);
  await vscode.window.showInformationMessage("Bridge unlinked on this computer. Revoke its server credential from the project board if it should no longer be accepted.");
}

async function createWorktreeManager(context: vscode.ExtensionContext, projectId: string, memberId: string): Promise<TaskWorktreeManager> {
  const repositoryRoot = context.globalState.get<string>(ROOT_KEY, "");
  if (!repositoryRoot) throw new Error("Configure the linked repository root first.");
  return new TaskWorktreeManager({
    projectId,
    memberId,
    repositoryRoot,
    managedRoot: join(homedir(), ".agentboard", "worktrees", projectId),
  });
}

async function startObserver(context: vscode.ExtensionContext): Promise<void> {
  await stopObserver();
  const config = await readBridgeConfig(context);
  const root = context.globalState.get<string>(ROOT_KEY, "");
  if (!root) throw new Error("Configure a repository root to start project change sharing.");
  const transport = new HttpBridgeTransport(config.apiBaseUrl, config.bridgeId, config.credential);
  const outbox = new LocalOutbox(join(homedir(), ".agentboard", "outbox", `${config.bridgeId}.json`));
  const hello = {
    type: "bridge.hello" as const,
    protocolVersion: 1 as const,
    bridgeId: config.bridgeId,
    projectId: config.projectId,
    lastAcknowledgedCursor: null,
  };
  await transport.connect(hello, config.credential);
  const observer = new RepositoryObserver({ projectId: config.projectId, root, outbox });
  await observer.start();
  const timer = setInterval(() => {
    void (async () => {
      try {
        await transport.connect(hello, config.credential);
        await outbox.flush(transport);
      } catch { /* durable outbox retries during the next polling interval */ }
    })();
  }, 3000);
  observerRuntime = { observers: new Map([[realpathSync(root), observer]]), outbox, transport, timer };
}

async function ensureObserverRoot(projectId: string, root: string): Promise<void> {
  if (!observerRuntime) return;
  const canonical = realpathSync(root);
  if (observerRuntime.observers.has(canonical)) return;
  const observer = new RepositoryObserver({ projectId, root: canonical, outbox: observerRuntime.outbox });
  await observer.start();
  observerRuntime.observers.set(canonical, observer);
}

async function stopObserver(): Promise<void> {
  if (!observerRuntime) return;
  clearInterval(observerRuntime.timer);
  for (const observer of observerRuntime.observers.values()) observer.stop();
  await observerRuntime.transport.close();
  observerRuntime = undefined;
}

async function createGateway(context: vscode.ExtensionContext): Promise<BridgeApi> {
  const pairing = await readBridgeConfig(context);
  return new BridgeApi(pairing.apiBaseUrl, pairing.bridgeId, pairing.projectId, pairing.credential);
}

async function readBridgeConfig(context: vscode.ExtensionContext): Promise<{ apiBaseUrl: string; bridgeId: string; projectId: string; credential: string }> {
  const config = vscode.workspace.getConfiguration("agentboard");
  const rawConfig = await context.secrets.get(CONFIG_KEY);
  const bridgeConfig = rawConfig ? JSON.parse(rawConfig) as { apiBaseUrl?: string; bridgeId?: string; projectId?: string } : {};
  const apiBaseUrl = bridgeConfig.apiBaseUrl || config.get("apiBaseUrl", "http://localhost:8000/api/v1");
  const bridgeId = bridgeConfig.bridgeId || "";
  const projectId = bridgeConfig.projectId || "";
  const credential = await context.secrets.get(CREDENTIAL_KEY);
  if (!bridgeId || !projectId || !credential) throw new Error("Configure a paired AgentBoard bridge first.");
  return { apiBaseUrl, bridgeId, projectId, credential };
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "AgentBoard request failed.";
}
