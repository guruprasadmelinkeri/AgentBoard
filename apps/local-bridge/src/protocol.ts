/** Wire types for the bridge's outbound authenticated channel. */
export type BridgeEventKind =
  | "repository.change"
  | "agent.progress"
  | "agent.question"
  | "agent.blocker"
  | "task.result";

export interface BridgeEvent {
  eventId: string;
  projectId: string;
  taskId: string | null;
  eventType: BridgeEventKind;
  occurredAt: string;
  payload: Record<string, unknown>;
}

export interface BridgeHello {
  type: "bridge.hello";
  protocolVersion: 1;
  bridgeId: string;
  projectId: string;
  lastAcknowledgedCursor: string | null;
}

export interface BridgeReady {
  type: "bridge.ready";
  protocolVersion: 1;
  bridgeId: string;
  projectId: string;
  replayCursor: string | null;
}

export interface ActivityAppend {
  type: "activity.append";
  event: BridgeEvent;
}

export interface ActivityAck {
  type: "activity.ack";
  eventId: string;
  cursor: string;
  sequence: number;
  duplicate: boolean;
}

export interface TaskOffer {
  id: string;
  projectId: string;
  ownerId: string;
  title: string;
  goal: string;
  acceptanceCriteria: string;
  status: string;
  revision: number;
  decisions: Array<{ id: string; title: string; decision: string; rationale: string | null }>;
  threads: Array<{
    threadId: string;
    title: string;
    messages: Array<{ id: string; body: string; createdAt: string }>;
  }>;
}

export interface BridgeTransport {
  /** Implementations must initiate an outbound connection only. */
  connect(hello: BridgeHello, credential: string): Promise<BridgeReady>;
  append(message: ActivityAppend): Promise<ActivityAck>;
  taskOffers?(): Promise<TaskOffer[]>;
  close(): Promise<void>;
}

export interface AgentAdapter {
  /** Agent-specific execution is intentionally provided by a later module. */
  readonly name: string;
}
