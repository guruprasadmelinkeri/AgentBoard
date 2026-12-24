export interface TaskOffer {
  id: string;
  projectId: string;
  ownerId: string | null;
  title: string;
  goal: string;
  acceptanceCriteria: string;
  status: string;
  revision: number;
  decisions?: Array<{ title: string; decision: string; rationale?: string | null }>;
  threads?: Array<{ title: string; messages: Array<{ body: string }> }>;
}

export interface TaskExecutionState {
  id: string;
  projectId: string;
  ownerId: string;
  status: string;
  revision: number;
}

export interface ApprovalReceipt {
  taskId: string;
  revision: number;
  status: "InProgress";
}

export interface ApprovalGateway {
  listTasks(): Promise<TaskOffer[]>;
  recordApproval(task: TaskOffer): Promise<ApprovalReceipt>;
  publishUpdate(task: TaskOffer, kind: "agent.progress" | "agent.question" | "agent.blocker", text: string): Promise<void>;
  reportStartFailure?(taskId: string, taskRevision: number, summary: string): Promise<void>;
}

export interface SessionLinkGateway {
  linkSession(sessionId: string, taskId: string): Promise<void>;
  unlinkSession(sessionId: string): Promise<void>;
}

export interface AgentAdapter {
  start(task: TaskOffer, workspaceRoot: string): Promise<void>;
  stop(taskId: string): Promise<void>;
  revalidate?(task: TaskOffer): Promise<boolean>;
}
