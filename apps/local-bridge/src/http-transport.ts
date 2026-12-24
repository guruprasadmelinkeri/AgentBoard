import type {
  ActivityAck,
  ActivityAppend,
  BridgeHello,
  BridgeReady,
  BridgeTransport,
  TaskOffer,
} from "./protocol.ts";

interface EventResponse {
  eventId: string;
  cursor: string;
  sequence: number;
  duplicate: boolean;
}

/** HTTPS polling implementation for the Module 7 FastAPI bridge endpoints. */
export class HttpBridgeTransport implements BridgeTransport {
  private connected = false;

  constructor(
    private readonly apiBaseUrl: string,
    private readonly bridgeId: string,
    private readonly credential: string,
    private readonly fetcher: typeof fetch = fetch,
  ) {
    const url = new URL(apiBaseUrl);
    if (url.protocol !== "https:" && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
      throw new Error("bridge API must use HTTPS outside localhost development");
    }
    if (!bridgeId || !credential) throw new Error("bridge identity and credential are required");
  }

  async connect(hello: BridgeHello, credential: string): Promise<BridgeReady> {
    if (credential !== this.credential || hello.bridgeId !== this.bridgeId) {
      throw new Error("bridge identity does not match configured credentials");
    }
    if (hello.protocolVersion !== 1) throw new Error("unsupported bridge protocol version");
    await this.request(`/bridges/${encodeURIComponent(this.bridgeId)}/heartbeat`, {
      method: "POST",
      body: JSON.stringify({ protocolVersion: "1", lastCursor: hello.lastAcknowledgedCursor }),
    });
    this.connected = true;
    return {
      type: "bridge.ready",
      protocolVersion: 1,
      bridgeId: hello.bridgeId,
      projectId: hello.projectId,
      replayCursor: hello.lastAcknowledgedCursor,
    };
  }

  async append(message: ActivityAppend): Promise<ActivityAck> {
    this.assertConnected();
    const response = await this.request<EventResponse>(
      `/bridges/${encodeURIComponent(this.bridgeId)}/events`,
      {
        method: "POST",
        body: JSON.stringify({
          eventId: message.event.eventId,
          taskId: message.event.taskId ?? undefined,
          eventType: message.event.eventType,
          payload: message.event.payload,
        }),
      },
    );
    if (response.eventId !== message.event.eventId || !response.cursor) {
      throw new Error("server acknowledgement does not match the queued event");
    }
    return {
      type: "activity.ack",
      eventId: response.eventId,
      cursor: response.cursor,
      sequence: response.sequence,
      duplicate: response.duplicate,
    };
  }

  async taskOffers(): Promise<TaskOffer[]> {
    this.assertConnected();
    return this.request<TaskOffer[]>(`/bridges/${encodeURIComponent(this.bridgeId)}/tasks`);
  }

  async close(): Promise<void> {
    this.connected = false;
  }

  private assertConnected(): void {
    if (!this.connected) throw new Error("bridge is not connected");
  }

  private async request<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
    const base = this.apiBaseUrl.replace(/\/$/, "");
    const response = await this.fetcher(`${base}${path}`, {
      ...init,
      headers: {
        Authorization: `Bearer ${this.credential}`,
        "Content-Type": "application/json",
        ...init.headers,
      },
    });
    if (!response.ok) throw new Error(`bridge API request failed with HTTP ${response.status}`);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }
}
