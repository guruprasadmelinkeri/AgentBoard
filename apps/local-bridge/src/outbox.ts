import { randomUUID } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import type { ActivityAck, BridgeEvent, BridgeTransport } from "./protocol.ts";

interface StoredEvent {
  event: BridgeEvent;
  enqueuedAt: string;
}

interface OutboxDocument {
  version: 1;
  events: StoredEvent[];
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.entries(value)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

export class LocalOutbox {
  private pendingWrites: Promise<void> = Promise.resolve();
  private readonly filePath: string;
  private readonly maxEvents: number;
  private readonly maxBytes: number;

  constructor(filePath: string, limits: { maxEvents?: number; maxBytes?: number } = {}) {
    this.filePath = filePath;
    this.maxEvents = limits.maxEvents ?? 10_000;
    this.maxBytes = limits.maxBytes ?? 50 * 1024 * 1024;
    if (!Number.isInteger(this.maxEvents) || this.maxEvents < 1) {
      throw new Error("maxEvents must be a positive integer");
    }
    if (!Number.isInteger(this.maxBytes) || this.maxBytes < 1) {
      throw new Error("maxBytes must be a positive integer");
    }
  }

  static event(
    projectId: string,
    eventType: BridgeEvent["eventType"],
    payload: Record<string, unknown>,
    taskId: string | null = null,
  ): BridgeEvent {
    return {
      eventId: randomUUID(),
      projectId,
      taskId,
      eventType,
      occurredAt: new Date().toISOString(),
      payload,
    };
  }

  async enqueue(event: BridgeEvent): Promise<void> {
    await this.enqueueMany([event]);
  }

  async enqueueMany(events: BridgeEvent[]): Promise<void> {
    await this.serialize(async () => {
      const document = await this.load();
      const additions: StoredEvent[] = [];
      for (const event of events) {
        const existing = document.events.find((item) => item.event.eventId === event.eventId);
        const pending = additions.find((item) => item.event.eventId === event.eventId);
        const matched = existing ?? pending;
        if (matched) {
          if (canonical(matched.event) !== canonical(event)) {
            throw new Error("eventId already exists with different event content");
          }
          continue;
        }
        additions.push({ event, enqueuedAt: new Date().toISOString() });
      }
      document.events.push(...additions);
      const bytes = Buffer.byteLength(JSON.stringify(document));
      if (document.events.length > this.maxEvents || bytes > this.maxBytes) {
        throw new OutboxCapacityError(document.events.length, bytes, this.maxEvents, this.maxBytes);
      }
      await this.save(document);
    });
  }

  async list(): Promise<BridgeEvent[]> {
    await this.pendingWrites;
    return (await this.load()).events.map(({ event }) => event);
  }

  async metrics(): Promise<{ pendingEvents: number; serializedBytes: number; maxEvents: number; maxBytes: number }> {
    await this.pendingWrites;
    const document = await this.load();
    return {
      pendingEvents: document.events.length,
      serializedBytes: Buffer.byteLength(JSON.stringify(document)),
      maxEvents: this.maxEvents,
      maxBytes: this.maxBytes,
    };
  }

  async acknowledge(ack: ActivityAck): Promise<void> {
    await this.serialize(async () => {
      const document = await this.load();
      const index = document.events.findIndex(({ event }) => event.eventId === ack.eventId);
      if (index < 0) return;
      document.events.splice(index, 1);
      await this.save(document);
    });
  }

  async flush(transport: Pick<BridgeTransport, "append">): Promise<number> {
    let acknowledged = 0;
    for (const event of await this.list()) {
      const ack = await transport.append({ type: "activity.append", event });
      if (ack.eventId !== event.eventId || !ack.cursor || ack.sequence < 1) {
        throw new Error("server acknowledgement does not match the queued event");
      }
      await this.acknowledge(ack);
      acknowledged += 1;
    }
    return acknowledged;
  }

  private async serialize(operation: () => Promise<void>): Promise<void> {
    const next = this.pendingWrites.then(operation);
    this.pendingWrites = next.catch(() => undefined);
    await next;
  }

  private async load(): Promise<OutboxDocument> {
    try {
      const parsed: unknown = JSON.parse(await readFile(this.filePath, "utf8"));
      if (
        !parsed ||
        typeof parsed !== "object" ||
        (parsed as OutboxDocument).version !== 1 ||
        !Array.isArray((parsed as OutboxDocument).events)
      ) {
        throw new Error("local outbox has an unsupported or invalid format");
      }
      return parsed as OutboxDocument;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return { version: 1, events: [] };
      throw error;
    }
  }

  private async save(document: OutboxDocument): Promise<void> {
    await mkdir(dirname(this.filePath), { recursive: true, mode: 0o700 });
    const tempPath = join(dirname(this.filePath), `.${randomUUID()}.tmp`);
    try {
      await writeFile(tempPath, JSON.stringify(document), { mode: 0o600, flag: "wx" });
      await rename(tempPath, this.filePath);
    } finally {
      await rm(tempPath, { force: true });
    }
  }
}

export class OutboxCapacityError extends Error {
  readonly code = "OUTBOX_CAPACITY_REACHED";

  constructor(
    readonly pendingEvents: number,
    readonly serializedBytes: number,
    readonly maxEvents: number,
    readonly maxBytes: number,
  ) {
    super("local outbox capacity reached; event was not queued and must be retried after delivery resumes");
    this.name = "OutboxCapacityError";
  }
}
