import { createHash, randomUUID } from "node:crypto";
import { execFile } from "node:child_process";
import { createReadStream } from "node:fs";
import { lstat, mkdir, readFile, readlink, realpath, rename, rm, stat, writeFile } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const TASK_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export interface TaskExecutionTarget {
  id: string;
  projectId: string;
  ownerId: string;
  revision: number;
}

export interface TaskWorktreeManagerOptions {
  projectId: string;
  memberId: string;
  repositoryRoot: string;
  managedRoot: string;
}

export interface TaskWorktree {
  taskId: string;
  projectId: string;
  ownerId: string;
  revision: number;
  branch: string;
  root: string;
  resumed: boolean;
}

export interface PublishPreparation {
  taskId: string;
  branch: string;
  files: Array<{ path: string; status: string; bytes: number | null }>;
  diffStat: string;
  confirmationToken: string;
}

interface TaskMarker {
  version: 1;
  taskId: string;
  projectId: string;
  ownerId: string;
  revision: number;
  branch: string;
}

interface ConfirmationState {
  task: TaskExecutionTarget;
  branch: string;
  fingerprint: string;
  committedHash?: string;
}

/** Creates isolated task worktrees; it never stages, commits, or pushes during task creation. */
export class TaskWorktreeManager {
  private repositoryRoot: string | null = null;
  private managedRoot: string | null = null;
  private readonly confirmations = new Map<string, ConfirmationState>();
  private readonly taskLocks = new Map<string, Promise<void>>();

  constructor(private readonly options: TaskWorktreeManagerOptions) {
    if (!options.projectId || !options.memberId) {
      throw new Error("projectId and memberId are required for task worktrees");
    }
  }

  async initialize(): Promise<void> {
    this.repositoryRoot = await realpath(this.options.repositoryRoot);
    const rootInfo = await stat(this.repositoryRoot);
    if (!rootInfo.isDirectory()) throw new Error("repositoryRoot must be a directory");
    await this.assertGitRoot(this.repositoryRoot);

    const requestedManagedRoot = resolve(this.options.managedRoot);
    await mkdir(requestedManagedRoot, { recursive: true, mode: 0o700 });
    this.managedRoot = await realpath(requestedManagedRoot);
    const managedInfo = await stat(this.managedRoot);
    if (!managedInfo.isDirectory()) throw new Error("managedRoot must be a directory");
    if (isInside(this.repositoryRoot, this.managedRoot) || isInside(this.managedRoot, this.repositoryRoot)) {
      throw new Error("managedRoot must be separate from the configured repository root");
    }
  }

  async ensureTaskWorktree(task: TaskExecutionTarget): Promise<TaskWorktree> {
    this.validateTask(task);
    return this.withTaskLock(task.id, async () => {
      if (!this.repositoryRoot || !this.managedRoot) await this.initialize();
      const branch = branchFor(task.id);
      const targetPath = join(this.managedRoot!, task.id);
      await this.assertManagedPath(targetPath);
      const markerPath = this.markerPath(task.id);
      let exists = await existsNoFollow(targetPath);
      if (exists) {
        const targetInfo = await lstat(targetPath);
        if (targetInfo.isSymbolicLink() || !targetInfo.isDirectory()) {
          throw new Error("managed task path exists but is not a safe directory");
        }
        const canonicalTarget = await realpath(targetPath);
        if (!isInside(this.managedRoot!, canonicalTarget)) {
          throw new Error("task worktree path escapes the bridge-managed root");
        }
        await this.assertWorktree(targetPath, branch);
        const marker = await this.readMarker(markerPath);
        if (!markerIdentityMatches(marker, task, branch) || marker.revision > task.revision) {
          throw new Error("existing task worktree metadata is stale or belongs to a different owner/project");
        }
        if (marker.revision < task.revision) {
          this.invalidateConfirmations(task.id);
          await this.writeMarker(markerPath, markerFor(task, branch));
        }
        return this.asWorktree(task, branch, targetPath, true);
      }

      const oldMarker = await this.tryReadMarker(markerPath);
      if (oldMarker && (!markerIdentityMatches(oldMarker, task, branch) || oldMarker.revision > task.revision)) {
        throw new Error("task metadata is stale or conflicts with the requested owner/project");
      }
      const branchExists = await this.branchExists(branch);
      if (branchExists) {
        await this.git(this.repositoryRoot!, ["worktree", "add", targetPath, branch]);
      } else {
        await this.git(this.repositoryRoot!, ["worktree", "add", "-b", branch, targetPath]);
      }
      exists = await existsNoFollow(targetPath);
      if (!exists) throw new Error("Git did not create the expected task worktree");
      await this.assertWorktree(targetPath, branch);
      if (oldMarker && oldMarker.revision < task.revision) this.invalidateConfirmations(task.id);
      await this.writeMarker(markerPath, markerFor(task, branch));
      return this.asWorktree(task, branch, targetPath, branchExists);
    });
  }

  /** Removes only a clean worktree; its task branch and marker remain available for recovery. */
  async cleanupTaskWorktree(task: TaskExecutionTarget): Promise<void> {
    this.validateTask(task);
    await this.withTaskLock(task.id, async () => {
      if (!this.repositoryRoot || !this.managedRoot) await this.initialize();
      const targetPath = join(this.managedRoot!, task.id);
      if (!(await existsNoFollow(targetPath))) return;
      await this.assertManagedPath(targetPath);
      await this.assertWorktree(targetPath, branchFor(task.id));
      const marker = await this.readMarker(this.markerPath(task.id));
      if (!markerIdentityMatches(marker, task, branchFor(task.id)) || marker.revision > task.revision) {
        throw new Error("task worktree metadata is stale or belongs to a different owner/project");
      }
      const status = await this.git(targetPath, ["status", "--porcelain=v1", "-z", "--untracked-files=all"]);
      if (status.stdout.length > 0) {
        throw new Error("cannot clean up a task worktree with uncommitted changes");
      }
      await this.git(this.repositoryRoot!, ["worktree", "remove", targetPath]);
      this.confirmations.forEach((value, token) => {
        if (value.task.id === task.id) this.confirmations.delete(token);
      });
    });
  }

  /** Summarizes changed paths and creates a one-use confirmation bound to the current diff. */
  async preparePublish(task: TaskExecutionTarget): Promise<PublishPreparation> {
    const worktree = await this.ensureTaskWorktree(task);
    const files = await this.changedFiles(worktree.root);
    if (files.length === 0) throw new Error("task worktree has no changed files to publish");
    const diffStat = await this.diffStat(worktree.root);
    const fingerprint = await this.changeFingerprint(worktree.root);
    const confirmationToken = randomUUID();
    this.confirmations.set(confirmationToken, { task, branch: worktree.branch, fingerprint });
    return { taskId: task.id, branch: worktree.branch, files, diffStat, confirmationToken };
  }

  /** Stages and commits only this task worktree, then pushes only its deterministic branch. */
  async confirmPublish(task: TaskExecutionTarget, confirmationToken: string): Promise<{ branch: string; commit: string }> {
    this.validateTask(task);
    const confirmation = this.confirmations.get(confirmationToken);
    if (!confirmation || !sameTask(confirmation.task, task)) {
      throw new Error("publish confirmation is missing, expired, or does not match this task revision");
    }
    const worktree = await this.ensureTaskWorktree(task);
    if (worktree.branch !== confirmation.branch) throw new Error("task branch changed after publish preparation");
    if (!confirmation.committedHash) {
      const currentFingerprint = await this.changeFingerprint(worktree.root);
      if (currentFingerprint !== confirmation.fingerprint) {
        this.confirmations.delete(confirmationToken);
        throw new Error("task worktree changed after review; prepare a new publish confirmation");
      }
      await this.requireConfiguredIdentity(worktree.root);
      await this.git(worktree.root, ["add", "--all", "--", "."]);
      const stagedContentFingerprint = await this.changeFingerprint(worktree.root);
      if (stagedContentFingerprint !== confirmation.fingerprint) {
        throw new Error("task worktree changed while staging; review the changed files and prepare a new publish");
      }
      await this.validateIndexMatchesWorktree(worktree.root);
      const staged = await this.git(worktree.root, ["diff", "--cached", "--quiet"], [0, 1]);
      if (staged.code === 0) throw new Error("task worktree has no staged changes to commit");
      await this.git(worktree.root, ["commit", "-m", `AgentBoard task ${task.id}`]);
      confirmation.committedHash = (await this.git(worktree.root, ["rev-parse", "HEAD"])).stdout.trim();
    }
    const branchNow = (await this.git(worktree.root, ["branch", "--show-current"])).stdout.trim();
    if (branchNow !== confirmation.branch) throw new Error("refusing to push from a different task branch");
    await this.git(worktree.root, ["push", "origin", `HEAD:refs/heads/${confirmation.branch}`]);
    this.confirmations.delete(confirmationToken);
    return { branch: confirmation.branch, commit: confirmation.committedHash };
  }

  private validateTask(task: TaskExecutionTarget): void {
    if (!TASK_ID_PATTERN.test(task.id)) throw new Error("task ID must be a UUID");
    if (task.projectId !== this.options.projectId) throw new Error("task project does not match this bridge");
    if (task.ownerId !== this.options.memberId) throw new Error("task is not owned by this bridge member");
    if (!Number.isInteger(task.revision) || task.revision < 1) throw new Error("task revision must be a positive integer");
  }

  private async withTaskLock<T>(taskId: string, operation: () => Promise<T>): Promise<T> {
    const previous = this.taskLocks.get(taskId) ?? Promise.resolve();
    let release!: () => void;
    const lock = new Promise<void>((resolveLock) => {
      release = resolveLock;
    });
    const queued = previous.then(() => lock);
    this.taskLocks.set(taskId, queued);
    await previous;
    try {
      return await operation();
    } finally {
      release();
      if (this.taskLocks.get(taskId) === queued) this.taskLocks.delete(taskId);
    }
  }

  private async assertGitRoot(root: string): Promise<void> {
    const top = (await this.git(root, ["rev-parse", "--show-toplevel"])).stdout.trim();
    if ((await realpath(top)) !== root) throw new Error("repositoryRoot must be the Git worktree root");
  }

  private async assertManagedPath(targetPath: string): Promise<void> {
    const parent = dirname(targetPath);
    await mkdir(parent, { recursive: true, mode: 0o700 });
    const canonicalParent = await realpath(parent);
    if (canonicalParent !== this.managedRoot) throw new Error("task parent escaped the managed worktree root");
    if (!isInside(this.managedRoot!, resolve(targetPath))) throw new Error("task path escaped the managed root");
  }

  private async assertWorktree(targetPath: string, expectedBranch: string): Promise<void> {
    const canonical = await realpath(targetPath);
    if (!isInside(this.managedRoot!, canonical)) throw new Error("task worktree escaped the managed root");
    const top = (await this.git(canonical, ["rev-parse", "--show-toplevel"])).stdout.trim();
    if ((await realpath(top)) !== canonical) throw new Error("managed task directory is not a Git worktree root");
    const branch = (await this.git(canonical, ["branch", "--show-current"])).stdout.trim();
    if (branch !== expectedBranch) throw new Error("task worktree is checked out on an unexpected branch");
  }

  private async branchExists(branch: string): Promise<boolean> {
    const result = await this.git(this.repositoryRoot!, ["show-ref", "--verify", "--quiet", `refs/heads/${branch}`], [0, 1]);
    return result.code === 0;
  }

  private async changedFiles(worktreeRoot: string): Promise<PublishPreparation["files"]> {
    const { stdout } = await this.git(worktreeRoot, ["status", "--porcelain=v1", "-z", "--untracked-files=all"]);
    const records = stdout.split("\0");
    const files: PublishPreparation["files"] = [];
    for (let index = 0; index < records.length; index += 1) {
      const record = records[index];
      if (!record) continue;
      const status = record.slice(0, 2);
      const path = record.slice(3).replaceAll("\\", "/");
      if (!path || isAbsolute(path) || path.split("/").some((part) => part === "..")) continue;
      const absolute = resolve(worktreeRoot, path);
      if (!isInside(worktreeRoot, absolute)) throw new Error("changed task path escapes its worktree");
      let bytes: number | null = null;
      try {
        const info = await lstat(absolute);
        bytes = info.size;
        if (info.isSymbolicLink()) {
          const target = await realpath(absolute);
          if (!isInside(worktreeRoot, target)) {
            files.push({ path, status, bytes: null });
            continue;
          }
        }
      } catch {
        // Deleted files have no present bytes but are still part of the reviewed change list.
      }
      files.push({ path, status, bytes });
      if (status.includes("R") || status.includes("C")) index += 1;
    }
    return files.sort((a, b) => a.path.localeCompare(b.path));
  }

  private async diffStat(worktreeRoot: string): Promise<string> {
    const { stdout } = await this.git(worktreeRoot, ["diff", "--stat", "HEAD", "--", "."], [0]);
    const files = await this.changedFiles(worktreeRoot);
    const untracked = files.filter((file) => file.status === "??");
    const suffix = untracked.map((file) => `untracked: ${file.path}`).join("\n");
    return [stdout.trim(), suffix].filter(Boolean).join("\n");
  }

  private async changeFingerprint(worktreeRoot: string): Promise<string> {
    const files = await this.changedFiles(worktreeRoot);
    const records: Array<Record<string, string | number>> = [];
    for (const file of files) {
      const absolute = resolve(worktreeRoot, file.path);
      if (!isInside(worktreeRoot, absolute)) throw new Error("changed task path escapes its worktree");
      try {
        const info = await lstat(absolute);
        if (info.isSymbolicLink()) {
          records.push({ path: file.path, type: "symlink", target: await readlink(absolute), mode: info.mode });
        } else if (info.isFile()) {
          const canonical = await realpath(absolute);
          if (!isInside(worktreeRoot, canonical)) throw new Error("changed task file resolves outside its worktree");
          records.push({ path: file.path, type: "file", hash: await hashFile(canonical), mode: info.mode });
        } else {
          records.push({
            path: file.path,
            type: info.isDirectory() ? "directory" : "other",
            mode: info.mode,
            size: info.size,
            mtimeMs: info.mtimeMs,
          });
        }
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") {
          records.push({ path: file.path, type: "deleted" });
        } else {
          throw error;
        }
      }
    }
    return createHash("sha256").update(JSON.stringify(records)).digest("hex");
  }

  private async validateIndexMatchesWorktree(worktreeRoot: string): Promise<void> {
    const indexOutput = await this.git(worktreeRoot, ["ls-files", "--stage", "-z"]);
    const index = new Map<string, { mode: string; objectId: string }>();
    for (const record of indexOutput.stdout.split("\0")) {
      if (!record) continue;
      const tab = record.indexOf("\t");
      if (tab < 0) throw new Error("Git index returned an invalid record");
      const [mode, objectId] = record.slice(0, tab).split(" ");
      index.set(record.slice(tab + 1), { mode, objectId });
    }

    for (const file of await this.changedFiles(worktreeRoot)) {
      const absolute = resolve(worktreeRoot, file.path);
      let info;
      try {
        info = await lstat(absolute);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
        if (index.has(file.path)) throw new Error(`staged content for deleted path does not match review: ${file.path}`);
        continue;
      }
      const staged = index.get(file.path);
      if (!staged) throw new Error(`changed path was not staged for publish: ${file.path}`);
      let workingObjectId: string;
      let workingMode: string;
      if (info.isSymbolicLink()) {
        const target = await readlink(absolute);
        workingObjectId = await this.hashGitBlob(worktreeRoot, Buffer.from(target));
        workingMode = "120000";
      } else if (info.isFile()) {
        const canonical = await realpath(absolute);
        if (!isInside(worktreeRoot, canonical)) throw new Error(`changed file resolves outside task worktree: ${file.path}`);
        const result = await this.git(worktreeRoot, ["hash-object", `--path=${file.path}`, "--", file.path]);
        workingObjectId = result.stdout.trim();
        workingMode = info.mode & 0o111 ? "100755" : "100644";
      } else if (info.isDirectory()) {
        workingObjectId = (await this.git(absolute, ["rev-parse", "HEAD"])).stdout.trim();
        workingMode = "160000";
      } else {
        throw new Error(`unsupported changed file type in task worktree: ${file.path}`);
      }
      if (staged.objectId !== workingObjectId || staged.mode !== workingMode) {
        throw new Error(`staged content changed during publish preparation: ${file.path}`);
      }
    }
  }

  private async hashGitBlob(worktreeRoot: string, content: Buffer): Promise<string> {
    const format = (await this.git(worktreeRoot, ["rev-parse", "--show-object-format"])).stdout.trim();
    const hash = createHash(format === "sha256" ? "sha256" : "sha1");
    hash.update(`blob ${content.byteLength}\0`);
    hash.update(content);
    return hash.digest("hex");
  }

  private async requireConfiguredIdentity(worktreeRoot: string): Promise<void> {
    try {
      await this.git(worktreeRoot, ["var", "GIT_AUTHOR_IDENT"]);
      await this.git(worktreeRoot, ["var", "GIT_COMMITTER_IDENT"]);
    } catch {
      throw new Error("configure git user.name and user.email before confirming this task publish");
    }
  }

  private async readMarker(path: string): Promise<TaskMarker> {
    const markerInfo = await lstat(path);
    if (markerInfo.isSymbolicLink() || !markerInfo.isFile()) throw new Error("task worktree metadata is not a regular file");
    return JSON.parse(await readFile(path, "utf8")) as TaskMarker;
  }

  private async tryReadMarker(path: string): Promise<TaskMarker | null> {
    try {
      return await this.readMarker(path);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
  }

  private async writeMarker(path: string, marker: TaskMarker): Promise<void> {
    const metadataRoot = dirname(path);
    await mkdir(metadataRoot, { recursive: true, mode: 0o700 });
    const canonicalMetadata = await realpath(metadataRoot);
    if (!isInside(this.managedRoot!, canonicalMetadata)) throw new Error("task metadata escaped the managed root");
    const temporary = join(metadataRoot, `.${randomUUID()}.tmp`);
    try {
      await writeFile(temporary, JSON.stringify(marker), { flag: "wx", mode: 0o600 });
      await rename(temporary, path);
    } finally {
      await rm(temporary, { force: true });
    }
  }

  private invalidateConfirmations(taskId: string): void {
    for (const [token, state] of this.confirmations) {
      if (state.task.id === taskId) this.confirmations.delete(token);
    }
  }

  private markerPath(taskId: string): string {
    return join(this.managedRoot!, ".metadata", `${taskId}.json`);
  }

  private asWorktree(task: TaskExecutionTarget, branch: string, root: string, resumed: boolean): TaskWorktree {
    return { taskId: task.id, projectId: task.projectId, ownerId: task.ownerId, revision: task.revision, branch, root, resumed };
  }

  private async git(cwd: string, args: string[], allowedCodes = [0]): Promise<{ stdout: string; code: number }> {
    try {
      const result = await execFileAsync("git", ["-C", cwd, ...args], {
        encoding: "buffer",
        timeout: 30_000,
        maxBuffer: 16 * 1024 * 1024,
      });
      return { stdout: result.stdout.toString("utf8"), code: 0 };
    } catch (error) {
      const failure = error as NodeJS.ErrnoException & { code?: number | string; stdout?: Buffer; stderr?: Buffer };
      const code = typeof failure.code === "number" ? failure.code : -1;
      if (allowedCodes.includes(code)) {
        return { stdout: failure.stdout?.toString("utf8") ?? "", code };
      }
      const stderr = failure.stderr?.toString("utf8").trim();
      throw new Error(stderr ? `git ${args[0]} failed: ${stderr}` : `git ${args[0]} failed`);
    }
  }
}

function branchFor(taskId: string): string {
  return `agentboard/task-${taskId}`;
}

function markerIdentityMatches(marker: TaskMarker, task: TaskExecutionTarget, branch: string): boolean {
  return (
    marker.version === 1 &&
    marker.taskId === task.id &&
    marker.projectId === task.projectId &&
    marker.ownerId === task.ownerId &&
    marker.branch === branch
  );
}

function markerFor(task: TaskExecutionTarget, branch: string): TaskMarker {
  return {
    version: 1,
    taskId: task.id,
    projectId: task.projectId,
    ownerId: task.ownerId,
    revision: task.revision,
    branch,
  };
}

function sameTask(a: TaskExecutionTarget, b: TaskExecutionTarget): boolean {
  return a.id === b.id && a.projectId === b.projectId && a.ownerId === b.ownerId && a.revision === b.revision;
}

async function existsNoFollow(path: string): Promise<boolean> {
  try {
    await lstat(path);
    return true;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

function isInside(root: string, target: string): boolean {
  const rel = relative(root, target);
  return rel === "" || (!rel.startsWith(`..${sep}`) && rel !== ".." && !isAbsolute(rel));
}

async function hashFile(path: string): Promise<string> {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk as Buffer);
  return hash.digest("hex");
}
