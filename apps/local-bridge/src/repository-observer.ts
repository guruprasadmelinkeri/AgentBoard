import { createHash, randomUUID } from "node:crypto";
import { execFile } from "node:child_process";
import { lstat, readFile, realpath, stat } from "node:fs/promises";
import { promisify } from "node:util";
import { isAbsolute, relative, resolve, sep } from "node:path";
import type { BridgeEvent } from "./protocol.ts";
import { LocalOutbox } from "./outbox.ts";

const execFileAsync = promisify(execFile);
const MAX_DIFF_BYTES = 8 * 1024;
const MAX_EVENT_PAYLOAD_BYTES = 18 * 1024;
const GENERATED_SEGMENTS = new Set([
  ".git",
  ".next",
  ".turbo",
  ".venv",
  "venv",
  "node_modules",
  "__pycache__",
  "dist",
  "build",
  "coverage",
  "out",
]);

export type ChangeKind = "added" | "modified" | "deleted" | "renamed" | "typechanged";

export interface ObservedFile {
  path: string;
  change: ChangeKind;
  diff?: string;
  contentIncluded: boolean;
  reason?: "outside-root" | "unreadable" | "binary" | "too-large" | "secret-scan-uncertain" | "event-limit";
}

export interface RepositoryObserverOptions {
  projectId: string;
  root: string;
  outbox: LocalOutbox;
  pollIntervalMs?: number;
  coalesceMs?: number;
  now?: () => Date;
}

interface StatusEntry {
  path: string;
  change: ChangeKind;
}

interface FingerprintedEntry extends StatusEntry {
  fingerprint: string;
  observed: ObservedFile;
}

/**
 * Cross-platform current-state observer. Git supplies ignore handling; periodic reconciliation
 * avoids relying on platform-specific recursive filesystem watcher behavior.
 */
export class RepositoryObserver {
  private rootPath: string | null = null;
  private previous = new Map<string, FingerprintedEntry>();
  private interval: NodeJS.Timeout | null = null;
  private debounce: NodeJS.Timeout | null = null;
  private reconcileInProgress: Promise<BridgeEvent | null> | null = null;
  private readonly pollIntervalMs: number;
  private readonly coalesceMs: number;
  private readonly now: () => Date;

  constructor(private readonly options: RepositoryObserverOptions) {
    this.pollIntervalMs = options.pollIntervalMs ?? 2_000;
    this.coalesceMs = options.coalesceMs ?? 500;
    this.now = options.now ?? (() => new Date());
    if (!options.projectId) throw new Error("projectId is required");
    if (this.pollIntervalMs < 250 || this.coalesceMs < 0) {
      throw new Error("poll interval must be at least 250ms and coalesceMs cannot be negative");
    }
  }

  async initialize(): Promise<void> {
    const canonicalRoot = await realpath(this.options.root);
    const rootInfo = await stat(canonicalRoot);
    if (!rootInfo.isDirectory()) throw new Error("configured repository root must be a directory");
    this.rootPath = canonicalRoot;
    await this.assertGitRepository();
  }

  /** Starts periodic reconciliation; repeated calls are harmless. */
  async start(): Promise<void> {
    if (!this.rootPath) await this.initialize();
    if (this.interval) return;
    // First reconciliation reports the current changed state after process startup/reconnect.
    await this.reconcile();
    this.interval = setInterval(() => this.reconcile().catch(() => undefined), this.pollIntervalMs);
    this.interval.unref?.();
  }

  stop(): void {
    if (this.interval) clearInterval(this.interval);
    if (this.debounce) clearTimeout(this.debounce);
    this.interval = null;
    this.debounce = null;
  }

  /** Allows a future native watcher to trigger a coalesced status reconciliation. */
  scheduleReconcile(): void {
    if (this.debounce) clearTimeout(this.debounce);
    this.debounce = setTimeout(() => {
      this.debounce = null;
      this.reconcile().catch(() => undefined);
    }, this.coalesceMs);
    this.debounce.unref?.();
  }

  async reconcile(): Promise<BridgeEvent | null> {
    if (this.reconcileInProgress) return this.reconcileInProgress;
    this.reconcileInProgress = this.performReconcile();
    try {
      return await this.reconcileInProgress;
    } finally {
      this.reconcileInProgress = null;
    }
  }

  private async performReconcile(): Promise<BridgeEvent | null> {
    if (!this.rootPath) await this.initialize();
    const entries = await this.readStatus();
    const current = new Map<string, FingerprintedEntry>();
    for (const entry of entries) {
      const observed = await this.inspect(entry);
      const fingerprint = createHash("sha256")
        .update(JSON.stringify({ change: entry.change, diff: observed.diff, reason: observed.reason }))
        .digest("hex");
      current.set(entry.path, { ...entry, fingerprint, observed });
    }

    // A path that disappeared from Git's changed set was reverted to HEAD. No event is needed
    // for the revert in this metadata-first MVP; a later observer can enrich this model.
    const changed = [...current.values()].filter(
      (entry) => this.previous.get(entry.path)?.fingerprint !== entry.fingerprint,
    );
    if (changed.length === 0) {
      this.previous = current;
      return null;
    }

    const observations = changed.map(({ observed }) => fitPayloadLimit(observed));
    const chunks = chunkFiles(observations);
    const occurredAt = this.now().toISOString();
    const events: BridgeEvent[] = chunks.map((files) => ({
      eventId: randomUUID(),
      projectId: this.options.projectId,
      taskId: null,
      eventType: "repository.change",
      occurredAt,
      payload: { root: ".", files, source: "git-status-reconciliation" },
    }));
    await this.options.outbox.enqueueMany(events);
    this.previous = current;
    return events[0] ?? null;
  }

  private async assertGitRepository(): Promise<void> {
    const result = await execFileAsync("git", ["-C", this.rootPath!, "rev-parse", "--show-toplevel"], {
      encoding: "utf8",
      timeout: 5_000,
      maxBuffer: 16 * 1024,
    });
    const repositoryRoot = await realpath(result.stdout.trim());
    if (repositoryRoot !== this.rootPath) {
      throw new Error("configured repository root must be the Git worktree root");
    }
  }

  private async readStatus(): Promise<StatusEntry[]> {
    const { stdout } = await execFileAsync(
      "git",
      ["-C", this.rootPath!, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
      { encoding: "buffer", timeout: 10_000, maxBuffer: 2 * 1024 * 1024 },
    );
    const records = stdout.toString("utf8").split("\0");
    const entries: StatusEntry[] = [];
    for (let index = 0; index < records.length; index += 1) {
      const record = records[index];
      if (!record) continue;
      const code = record.slice(0, 2);
      const path = record.slice(3).replaceAll("\\", "/");
      if (!path || isAbsolute(path) || path.split("/").some((part) => part === "..")) continue;
      if (isGeneratedPath(path)) continue;
      const change = statusKind(code);
      entries.push({ path, change });
      // Porcelain -z emits a second NUL field for the source of a rename/copy. The destination
      // is the first field, which is the only path we expose in the activity record.
      if (code.includes("R") || code.includes("C")) index += 1;
    }
    return entries.sort((a, b) => a.path.localeCompare(b.path));
  }

  private async inspect(entry: StatusEntry): Promise<ObservedFile> {
    const result: ObservedFile = { path: entry.path, change: entry.change, contentIncluded: false };
    const target = resolve(this.rootPath!, entry.path);
    if (!isInside(this.rootPath!, target)) return { ...result, reason: "outside-root" };
    try {
      const info = await lstat(target);
      if (info.isSymbolicLink()) {
        const canonicalTarget = await realpath(target);
        if (!isInside(this.rootPath!, canonicalTarget)) return { ...result, reason: "outside-root" };
      }
      const diff = await this.readDiff(entry, target);
      if (diff === null) return { ...result, reason: "unreadable" };
      if (Buffer.byteLength(diff) > MAX_DIFF_BYTES) return { ...result, reason: "too-large" };
      if (diff.includes("\0")) return { ...result, reason: "binary" };
      const scanned = redactSecrets(diff);
      if (!scanned.safe) return { ...result, reason: "secret-scan-uncertain" };
      result.diff = scanned.text;
      result.contentIncluded = true;
      return result;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT" && entry.change === "deleted") {
        try {
          const diff = await this.gitDiff(entry.path);
          if (Buffer.byteLength(diff) > MAX_DIFF_BYTES) return { ...result, reason: "too-large" };
          const scanned = redactSecrets(diff);
          if (!scanned.safe) return { ...result, reason: "secret-scan-uncertain" };
          return { ...result, diff: scanned.text, contentIncluded: true };
        } catch {
          return { ...result, reason: "unreadable" };
        }
      }
      return { ...result, reason: "unreadable" };
    }
  }

  private async readDiff(entry: StatusEntry, target: string): Promise<string | null> {
    const diff = await this.gitDiff(entry.path);
    if (diff) return diff;
    if (entry.change !== "added") return "";
    const canonicalTarget = await realpath(target);
    if (!isInside(this.rootPath!, canonicalTarget)) return null;
    const contents = await readFile(canonicalTarget);
    if (contents.byteLength > MAX_DIFF_BYTES) return "x".repeat(MAX_DIFF_BYTES + 1);
    if (contents.includes(0)) return "\0";
    const text = contents.toString("utf8");
    const lines = text.replace(/\r\n/g, "\n").split("\n");
    return [
      `diff --git a/${entry.path} b/${entry.path}`,
      "new file",
      ...lines.map((line) => `+${line}`),
    ].join("\n");
  }

  private async gitDiff(path: string): Promise<string> {
    const { stdout } = await execFileAsync(
      "git",
      ["-C", this.rootPath!, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=2", "HEAD", "--", path],
      { encoding: "buffer", timeout: 10_000, maxBuffer: MAX_DIFF_BYTES + 8 * 1024 },
    );
    return stdout.toString("utf8");
  }
}

function statusKind(code: string): ChangeKind {
  if (code.includes("R")) return "renamed";
  if (code.includes("T")) return "typechanged";
  if (code === "??" || code.includes("A")) return "added";
  if (code === " D" || code === "D ") return "deleted";
  return "modified";
}

function isGeneratedPath(path: string): boolean {
  const parts = path.split("/");
  return parts.some((part) => GENERATED_SEGMENTS.has(part)) || /\.(?:pyc|pyo|tsbuildinfo|log)$/i.test(path);
}

function isInside(root: string, target: string): boolean {
  const rel = relative(root, target);
  return rel === "" || (!rel.startsWith(`..${sep}`) && rel !== ".." && !isAbsolute(rel));
}

interface ScanResult {
  safe: boolean;
  text: string;
}

function redactSecrets(input: string): ScanResult {
  let text = input.replace(
    /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
    "[REDACTED PRIVATE KEY]",
  );
  text = text.replace(
    /\b((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?):\/\/)[^\s/@:]+:[^\s/@]+@/gi,
    "$1[REDACTED]@",
  );
  text = text.replace(/(\bAuthorization[ \t]*:[ \t]*Bearer[ \t]+)[^\s"'`,;]+/gi, "$1[REDACTED TOKEN]");
  text = text.replace(/\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, "[REDACTED JWT]");
  text = text.replace(/\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16})\b/g, "[REDACTED TOKEN]");
  text = text.replace(
    /((?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|signing[_-]?key|database[_-]?url|aws[_-]?secret[_-]?access[_-]?key)[ \t]*[:=][ \t]*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)/gi,
    (_match, prefix: string) => `${prefix}[REDACTED]`,
  );

  // If a likely credential marker remains without a parseable value, fail closed for this diff.
  if (/\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|signing[_-]?key|database[_-]?url|aws[_-]?secret[_-]?access[_-]?key)[ \t]*[:=][ \t]*(?:$|[\r\n])/im.test(text)) {
    return { safe: false, text: "" };
  }
  return { safe: true, text };
}

function fitPayloadLimit(file: ObservedFile): ObservedFile {
  if (Buffer.byteLength(JSON.stringify({ root: ".", files: [file], source: "git-status-reconciliation" })) <= MAX_EVENT_PAYLOAD_BYTES) {
    return file;
  }
  const metadataOnly: ObservedFile = {
    path: file.path,
    change: file.change,
    contentIncluded: false,
    reason: "event-limit",
  };
  if (Buffer.byteLength(JSON.stringify({ root: ".", files: [metadataOnly], source: "git-status-reconciliation" })) > MAX_EVENT_PAYLOAD_BYTES) {
    throw new Error("single repository path metadata exceeds the server event limit");
  }
  return metadataOnly;
}

function chunkFiles(files: ObservedFile[]): ObservedFile[][] {
  const chunks: ObservedFile[][] = [];
  let current: ObservedFile[] = [];
  for (const file of files) {
    const candidate = [...current, file];
    const payload = { root: ".", files: candidate, source: "git-status-reconciliation" };
    if (Buffer.byteLength(JSON.stringify(payload)) <= MAX_EVENT_PAYLOAD_BYTES) {
      current = candidate;
    } else {
      if (current.length === 0) throw new Error("repository event could not fit the server payload limit");
      chunks.push(current);
      current = [file];
    }
  }
  if (current.length > 0) chunks.push(current);
  return chunks;
}
