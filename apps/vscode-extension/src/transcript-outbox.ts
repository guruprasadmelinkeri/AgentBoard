import type { TaskOffer } from "./protocol.js";

export interface TranscriptState {
  get<T>(key: string, defaultValue: T): T;
  update(key: string, value: unknown): Promise<void>;
}

export interface TranscriptUploader {
  uploadTranscript(sessionId: string, taskId: string, text: string, eventId: string): Promise<void>;
}

interface PendingTranscript {
  eventId: string;
  sessionId: string;
  taskId: string;
  text: string;
}

const STORAGE_KEY = "agentboard.pendingTranscripts.v1";
const MAX_QUEUE = 100;
const MAX_CHUNK_CHARS = 50_000;

export class TranscriptQueueCapacityError extends Error {
  constructor(readonly maxPending: number) {
    super(`Transcript upload queue reached its ${maxPending}-item limit`);
    this.name = "TranscriptQueueCapacityError";
  }
}

/** Stores only explicitly linked transcript fragments and retries them with stable IDs. */
export class TranscriptOutbox {
  constructor(private readonly state: TranscriptState, private readonly uploader: TranscriptUploader) {}

  async enqueue(task: Pick<TaskOffer, "id">, sessionId: string, text: string): Promise<void> {
    if (!sessionId || !text) return;
    let queue = [...this.state.get<PendingTranscript[]>(STORAGE_KEY, [])];
    if (queue.length >= MAX_QUEUE) throw new TranscriptQueueCapacityError(MAX_QUEUE);
    queue.push({ eventId: crypto.randomUUID(), sessionId, taskId: task.id, text: text.slice(0, MAX_CHUNK_CHARS) });
    await this.state.update(STORAGE_KEY, queue);
    await this.flush();
  }

  async flush(): Promise<number> {
    let queue = [...this.state.get<PendingTranscript[]>(STORAGE_KEY, [])];
    let uploaded = 0;
    while (queue.length) {
      const item = queue[0];
      try { await this.uploader.uploadTranscript(item.sessionId, item.taskId, item.text, item.eventId); }
      catch { break; }
      queue = queue.slice(1);
      await this.state.update(STORAGE_KEY, queue);
      uploaded += 1;
    }
    return uploaded;
  }

  async discardSession(sessionId: string): Promise<void> {
    const remaining = this.state.get<PendingTranscript[]>(STORAGE_KEY, []).filter(
      (item) => item.sessionId !== sessionId,
    );
    await this.state.update(STORAGE_KEY, remaining);
  }

  pendingCount(): number { return this.state.get<PendingTranscript[]>(STORAGE_KEY, []).length; }
  hasCapacity(): boolean { return this.pendingCount() < MAX_QUEUE; }
}
