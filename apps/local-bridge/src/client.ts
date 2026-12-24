import type { BridgeEvent, BridgeHello, BridgeReady, BridgeTransport, TaskOffer } from "./protocol.ts";
import { LocalOutbox } from "./outbox.ts";

export interface BridgeConfig {
  bridgeId: string;
  projectId: string;
  credential: string;
  configuredRoot: string;
  lastAcknowledgedCursor: string | null;
}

/** Coordinates pairing and durable event delivery without exposing a remote command surface. */
export class BridgeClient {
  private ready: BridgeReady | null = null;
  readonly config: BridgeConfig;
  private readonly transport: BridgeTransport;
  private readonly outbox: LocalOutbox;

  constructor(
    config: BridgeConfig,
    transport: BridgeTransport,
    outbox: LocalOutbox,
  ) {
    this.config = config;
    this.transport = transport;
    this.outbox = outbox;
    if (!config.bridgeId || !config.projectId || !config.credential || !config.configuredRoot) {
      throw new Error("bridge identity, credential, project, and configured root are required");
    }
  }

  async connect(): Promise<BridgeReady> {
    const hello: BridgeHello = {
      type: "bridge.hello",
      protocolVersion: 1,
      bridgeId: this.config.bridgeId,
      projectId: this.config.projectId,
      lastAcknowledgedCursor: this.config.lastAcknowledgedCursor,
    };
    this.ready = await this.transport.connect(hello, this.config.credential);
    if (
      this.ready.protocolVersion !== 1 ||
      this.ready.bridgeId !== this.config.bridgeId ||
      this.ready.projectId !== this.config.projectId
    ) {
      await this.transport.close();
      this.ready = null;
      throw new Error("bridge handshake identity or protocol version mismatch");
    }
    await this.outbox.flush(this.transport);
    return this.ready;
  }

  async flush(): Promise<number> {
    if (!this.ready) throw new Error("bridge is not connected");
    return this.outbox.flush(this.transport);
  }

  async publish(event: BridgeEvent): Promise<void> {
    if (event.projectId !== this.config.projectId) {
      throw new Error("event project does not match this bridge's configured project");
    }
    await this.outbox.enqueue(event);
    if (this.ready) await this.outbox.flush(this.transport);
  }

  async taskOffers(): Promise<TaskOffer[]> {
    if (!this.ready) throw new Error("bridge is not connected");
    if (!this.transport.taskOffers) throw new Error("configured transport does not support task polling");
    const offers = await this.transport.taskOffers();
    return offers.filter((task) => task.projectId === this.config.projectId);
  }

  async disconnect(): Promise<void> {
    this.ready = null;
    await this.transport.close();
  }
}
