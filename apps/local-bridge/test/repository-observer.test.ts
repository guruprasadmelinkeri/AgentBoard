import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdir, mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { LocalOutbox } from "../src/outbox.ts";
import { RepositoryObserver } from "../src/repository-observer.ts";

async function repositoryFixture(): Promise<{
  directory: string;
  root: string;
  outbox: LocalOutbox;
  observer: RepositoryObserver;
}> {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-observer-"));
  const root = join(directory, "repo");
  await mkdir(root);
  execFileSync("git", ["init", "-q", root]);
  execFileSync("git", ["-C", root, "config", "user.name", "AgentBoard Test"]);
  execFileSync("git", ["-C", root, "config", "user.email", "test@example.invalid"]);
  await writeFile(join(root, ".gitignore"), "ignored.txt\n");
  await writeFile(join(root, "tracked.txt"), "baseline\n");
  execFileSync("git", ["-C", root, "add", ".gitignore", "tracked.txt"]);
  execFileSync("git", ["-C", root, "commit", "-qm", "baseline"]);
  const outbox = new LocalOutbox(join(directory, "state", "outbox.json"));
  const observer = new RepositoryObserver({ projectId: "project-1", root, outbox });
  await observer.initialize();
  return { directory, root, outbox, observer };
}

function eventFiles(event: { payload: Record<string, unknown> }) {
  return event.payload.files as Array<{
    path: string;
    change: string;
    contentIncluded: boolean;
    diff?: string;
    reason?: string;
  }>;
}

test("observer filters ignored/generated paths, batches status, and redacts known secrets", async () => {
  const fixture = await repositoryFixture();
  try {
    await writeFile(join(fixture.root, "tracked.txt"), 'token = "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"\n');
    await writeFile(join(fixture.root, "new.txt"), "hello\n");
    await writeFile(
      join(fixture.root, "secrets.env"),
      "DATABASE_URL=postgres://alice:correcthorsebatterystaple@db.example/app\nPRIVATE_KEY=topsecret-inline-value\n",
    );
    await writeFile(
      join(fixture.root, "credentials.env"),
      "Authorization: Bearer abc.def.ghi\nJWT=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.signaturepayload123456\nAWS_ACCESS_KEY_ID=ASIAABCDEFGHIJKLMNOP\n",
    );
    await writeFile(join(fixture.root, "ignored.txt"), "must stay local\n");
    await mkdir(join(fixture.root, "node_modules"), { recursive: true });
    await writeFile(join(fixture.root, "node_modules", "package.js"), "generated\n");

    const event = await fixture.observer.reconcile();
    assert.ok(event);
    const files = eventFiles(event);
    assert.deepEqual(files.map((file) => file.path), ["credentials.env", "new.txt", "secrets.env", "tracked.txt"]);
    const tracked = files.find((file) => file.path === "tracked.txt");
    assert.equal(tracked?.contentIncluded, true);
    assert.match(tracked?.diff ?? "", /\[REDACTED\]/);
    assert.doesNotMatch(tracked?.diff ?? "", /ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456/);
    const secrets = files.find((file) => file.path === "secrets.env");
    assert.equal(secrets?.contentIncluded, true);
    assert.doesNotMatch(secrets?.diff ?? "", /correcthorsebatterystaple|topsecret-inline-value/);
    assert.match(secrets?.diff ?? "", /\[REDACTED\]/);
    const credentials = files.find((file) => file.path === "credentials.env");
    assert.equal(credentials?.contentIncluded, true);
    assert.doesNotMatch(credentials?.diff ?? "", /abc\.def\.ghi|eyJhbGciOiJIUzI1NiJ9|ASIAABCDEFGHIJKLMNOP/);
    assert.match(credentials?.diff ?? "", /\[REDACTED TOKEN\]/);
    assert.match(credentials?.diff ?? "", /\[REDACTED JWT\]/);
    assert.equal(await fixture.observer.reconcile(), null);
    assert.equal((await fixture.outbox.list()).length, 1);
  } finally {
    fixture.observer.stop();
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("observer chunks many changes below the 20KB server limit", async () => {
  const fixture = await repositoryFixture();
  try {
    for (let index = 0; index < 5; index += 1) {
      await writeFile(join(fixture.root, `chunk-${index}.txt`), `${String(index)}:${"x".repeat(7 * 1024)}\n`);
    }
    await fixture.observer.reconcile();
    const events = await fixture.outbox.list();
    assert.ok(events.length > 1);
    assert.ok(events.every((event) => Buffer.byteLength(JSON.stringify(event.payload)) <= 18 * 1024));
    assert.equal(events.flatMap((event) => eventFiles(event)).length, 5);
  } finally {
    fixture.observer.stop();
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("observer rejects a symlink whose real target is outside the configured root", async () => {
  const fixture = await repositoryFixture();
  const outside = join(fixture.directory, "outside.txt");
  try {
    await writeFile(outside, "outside-root-sensitive-content\n");
    try {
      await symlink(outside, join(fixture.root, "external.txt"));
    } catch {
      return;
    }
    const event = await fixture.observer.reconcile();
    assert.ok(event);
    const external = eventFiles(event).find((file) => file.path === "external.txt");
    assert.equal(external?.contentIncluded, false);
    assert.equal(external?.reason, "outside-root");
    assert.doesNotMatch(JSON.stringify(event.payload), /outside-root-sensitive-content/);
  } finally {
    fixture.observer.stop();
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("observer falls back to metadata when diffs are too large or secret scanning is uncertain", async () => {
  const fixture = await repositoryFixture();
  try {
    await writeFile(join(fixture.root, "big.txt"), "x".repeat(33 * 1024));
    await writeFile(join(fixture.root, "uncertain.txt"), "secret =\nvalue follows on another line\n");
    const event = await fixture.observer.reconcile();
    assert.ok(event);
    const files = eventFiles(event);
    const big = files.find((file) => file.path === "big.txt");
    const uncertain = files.find((file) => file.path === "uncertain.txt");
    assert.equal(big?.contentIncluded, false);
    assert.equal(big?.reason, "too-large");
    assert.equal(uncertain?.contentIncluded, false);
    assert.equal(uncertain?.reason, "secret-scan-uncertain");
  } finally {
    fixture.observer.stop();
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("a fresh observer reports current Git changes after reconnect", async () => {
  const fixture = await repositoryFixture();
  try {
    assert.equal(await fixture.observer.reconcile(), null);
    await writeFile(join(fixture.root, "tracked.txt"), "changed while bridge was offline\n");
    const reconnected = new RepositoryObserver({
      projectId: "project-1",
      root: fixture.root,
      outbox: fixture.outbox,
    });
    await reconnected.initialize();
    const event = await reconnected.reconcile();
    assert.ok(event);
    assert.deepEqual(eventFiles(event).map((file) => file.path), ["tracked.txt"]);
    reconnected.stop();
  } finally {
    fixture.observer.stop();
    await rm(fixture.directory, { recursive: true, force: true });
  }
});

test("outbox backpressure does not advance observer state and loses no change", async () => {
  const directory = await mkdtemp(join(tmpdir(), "agentboard-observer-capacity-"));
  const root = join(directory, "repo");
  try {
    await mkdir(root);
    execFileSync("git", ["init", "-q", root]);
    execFileSync("git", ["-C", root, "config", "user.name", "AgentBoard Test"]);
    execFileSync("git", ["-C", root, "config", "user.email", "test@example.invalid"]);
    await writeFile(join(root, "tracked.txt"), "baseline\n");
    execFileSync("git", ["-C", root, "add", "tracked.txt"]);
    execFileSync("git", ["-C", root, "commit", "-qm", "baseline"]);
    const outbox = new LocalOutbox(join(directory, "outbox.json"), { maxEvents: 1, maxBytes: 50_000 });
    const existing = LocalOutbox.event("project-1", "agent.progress", { summary: "queued" });
    await outbox.enqueue(existing);
    await writeFile(join(root, "tracked.txt"), "changed while outbox is full\n");
    const observer = new RepositoryObserver({ projectId: "project-1", root, outbox });
    await observer.initialize();
    await assert.rejects(observer.reconcile(), /capacity reached/);
    await outbox.flush({
      append: async ({ event }) => ({
        type: "activity.ack",
        eventId: event.eventId,
        cursor: "cursor-1",
        sequence: 1,
        duplicate: false,
      }),
    });
    const retried = await observer.reconcile();
    assert.ok(retried);
    assert.deepEqual(eventFiles(retried).map((file) => file.path), ["tracked.txt"]);
    observer.stop();
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
