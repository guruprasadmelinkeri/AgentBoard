import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { TaskWorktreeManager, type TaskExecutionTarget } from "../src/task-worktrees.ts";

const projectId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const memberId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const taskA: TaskExecutionTarget = {
  id: "11111111-1111-4111-8111-111111111111",
  projectId,
  ownerId: memberId,
  revision: 3,
};
const taskB: TaskExecutionTarget = {
  id: "22222222-2222-4222-8222-222222222222",
  projectId,
  ownerId: memberId,
  revision: 1,
};

async function gitFixture() {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-worktree-"));
  const root = join(directory, "repository");
  const remote = join(directory, "origin.git");
  const managedRoot = join(directory, "bridge", "worktrees");
  await mkdir(root);
  execFileSync("git", ["init", "-q", "-b", "main", root]);
  execFileSync("git", ["-C", root, "config", "user.name", "Local Test User"]);
  execFileSync("git", ["-C", root, "config", "user.email", "local-test@example.invalid"]);
  await writeFile(join(root, "README.md"), "base\n");
  execFileSync("git", ["-C", root, "add", "README.md"]);
  execFileSync("git", ["-C", root, "commit", "-qm", "base"]);
  execFileSync("git", ["init", "-q", "--bare", remote]);
  execFileSync("git", ["-C", root, "remote", "add", "origin", remote]);
  execFileSync("git", ["-C", root, "push", "-qu", "origin", "main"]);
  const manager = new TaskWorktreeManager({ projectId, memberId, repositoryRoot: root, managedRoot });
  await manager.initialize();
  return { directory, root, remote, managedRoot, manager };
}

test("task worktrees are isolated and creation never pushes a task branch", async () => {
  const fixture = await gitFixture();
  try {
    const [first, second] = await Promise.all([
      fixture.manager.ensureTaskWorktree(taskA),
      fixture.manager.ensureTaskWorktree(taskB),
    ]);
    assert.notEqual(first.root, second.root);
    assert.equal(first.branch, `agentboard/task-${taskA.id}`);
    assert.equal(second.branch, `agentboard/task-${taskB.id}`);
    assert.equal(
      execFileSync("git", ["-C", fixture.root, "ls-remote", "--heads", "origin", first.branch], { encoding: "utf8" }).trim(),
      "",
    );
    await assert.rejects(
      fixture.manager.ensureTaskWorktree({ ...taskA, ownerId: "cccccccc-cccc-4ccc-8ccc-cccccccccccc" }),
      /not owned by this bridge member/,
    );
    await assert.rejects(
      fixture.manager.ensureTaskWorktree({ ...taskA, projectId: "dddddddd-dddd-4ddd-8ddd-dddddddddddd" }),
      /project does not match/,
    );
  } finally {
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("clean worktrees can be removed and recovered by a fresh manager", async () => {
  const fixture = await gitFixture();
  try {
    const created = await fixture.manager.ensureTaskWorktree(taskA);
    await fixture.manager.cleanupTaskWorktree(taskA);
    const nextManager = new TaskWorktreeManager({
      projectId,
      memberId,
      repositoryRoot: fixture.root,
      managedRoot: fixture.managedRoot,
    });
    const resumed = await nextManager.ensureTaskWorktree(taskA);
    assert.equal(resumed.root, created.root);
    assert.equal(resumed.resumed, true);
    await writeFile(join(resumed.root, "dirty.txt"), "keep this change\n");
    await assert.rejects(nextManager.cleanupTaskWorktree(taskA), /uncommitted changes/);
  } finally {
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("publish requires a visible confirmation and then commits and pushes only the task branch", async () => {
  const fixture = await gitFixture();
  try {
    const worktree = await fixture.manager.ensureTaskWorktree(taskA);
    await writeFile(join(worktree.root, "feature.txt"), "reviewed feature\n");
    const preparation = await fixture.manager.preparePublish(taskA);
    assert.equal(preparation.branch, `agentboard/task-${taskA.id}`);
    assert.deepEqual(preparation.files.map((file) => file.path), ["feature.txt"]);
    assert.equal(
      execFileSync("git", ["-C", fixture.root, "ls-remote", "--heads", "origin", preparation.branch], { encoding: "utf8" }).trim(),
      "",
    );
    const result = await fixture.manager.confirmPublish(taskA, preparation.confirmationToken);
    assert.equal(result.branch, preparation.branch);
    assert.ok(result.commit);
    const remoteRef = execFileSync("git", ["-C", fixture.root, "ls-remote", "--heads", "origin", preparation.branch], {
      encoding: "utf8",
    }).trim();
    assert.match(remoteRef, new RegExp(`\\srefs/heads/${preparation.branch.replaceAll("/", "\\/")}$`));
    await assert.rejects(
      fixture.manager.confirmPublish(taskA, preparation.confirmationToken),
      /missing, expired, or does not match/,
    );
  } finally {
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("publish confirmation expires when an untracked file changes after review", async () => {
  const fixture = await gitFixture();
  try {
    const worktree = await fixture.manager.ensureTaskWorktree(taskA);
    const filePath = join(worktree.root, "new-untracked.txt");
    await writeFile(filePath, "reviewed bytes\n");
    const preparation = await fixture.manager.preparePublish(taskA);
    await writeFile(filePath, "changed bytes after the user reviewed the file\n");
    await assert.rejects(
      fixture.manager.confirmPublish(taskA, preparation.confirmationToken),
      /changed after review/,
    );
    assert.equal(
      execFileSync("git", ["-C", worktree.root, "rev-parse", "HEAD"], { encoding: "utf8" }).trim(),
      execFileSync("git", ["-C", fixture.root, "rev-parse", "HEAD"], { encoding: "utf8" }).trim(),
    );
    assert.equal(
      execFileSync("git", ["-C", fixture.root, "ls-remote", "--heads", "origin", preparation.branch], { encoding: "utf8" }).trim(),
      "",
    );
  } finally {
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("same-owner task revision bumps resume a worktree but do not revive stale publish confirmations", async () => {
  const fixture = await gitFixture();
  const firstRevision = { ...taskA, revision: 1 };
  const retryRevision = { ...taskA, revision: 3 };
  try {
    const original = await fixture.manager.ensureTaskWorktree(firstRevision);
    await writeFile(join(original.root, "retry.txt"), "retry work\n");
    const resumed = await fixture.manager.ensureTaskWorktree(retryRevision);
    assert.equal(resumed.root, original.root);
    assert.equal(resumed.resumed, true);
    assert.equal(resumed.revision, 3);
    await assert.rejects(
      fixture.manager.ensureTaskWorktree({ ...taskA, revision: 2 }),
      /stale or belongs to a different owner\/project/,
    );
    await assert.rejects(
      fixture.manager.ensureTaskWorktree({
        ...retryRevision,
        ownerId: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
      }),
      /not owned by this bridge member/,
    );

    const preparation = await fixture.manager.preparePublish(retryRevision);
    await assert.rejects(
      fixture.manager.confirmPublish(firstRevision, preparation.confirmationToken),
      /does not match this task revision/,
    );
    const published = await fixture.manager.confirmPublish(retryRevision, preparation.confirmationToken);
    assert.equal(published.branch, `agentboard/task-${taskA.id}`);
  } finally {
    await rm(fixture.directory, { recursive: true, force: true });
  }
});
