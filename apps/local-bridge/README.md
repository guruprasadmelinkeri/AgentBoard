# AgentBoard Local Bridge

This package is the local companion-process boundary for AgentBoard. It is written in
TypeScript so the same protocol types can be shared with the VS Code extension. It provides an
HTTPS polling transport, protocol interfaces, a task-offer reader, and a durable event outbox.
Agent execution remains a separate roadmap module.

## Development

From the repository root:

```sh
node_modules/.bin/tsc --noEmit -p apps/local-bridge/tsconfig.json
node --experimental-strip-types --test apps/local-bridge/test/*.test.ts
```

The tests use Node's built-in test runner. No runtime dependency is required.

## Boundaries

- `HttpBridgeTransport` makes outbound HTTPS requests to the API. It uses the project-scoped,
  revocable bridge credential with the heartbeat, task-offer, and event-ingestion endpoints. The
  API never opens a local port or initiates a connection to the user's computer.
- `AgentAdapter` is the future platform seam for Codex and other coding agents. This module does
  not start agents or run commands.
- The bridge configuration binds to one project and one explicitly configured repository root.
  The observer is responsible for ensuring every reported path is inside that root.
- The outbox persists stable event IDs before delivery. Identical retries are deduplicated;
  conflicting reuse of an ID is rejected. A queued item is removed only after a matching server
  acknowledgement, so a disconnect can safely retry the same event.
- The repository observer reconciles Git's current status at a configurable interval and batches
  the changed paths in one event. Git ignore rules are honored; generated and dependency paths
  are filtered. Each reported path is resolved under the configured real root before reading.
- Diff text is capped at 32 KiB per path. Known credential formats and common secret assignments
  are redacted. Binary, oversized, unreadable, out-of-root, or uncertain content is reported as
  path and change metadata only.

Outbox files are written atomically with owner-only permissions on POSIX systems. They contain
event payloads, so deployments should keep the data directory private and apply retention or
disk monitoring. The default ceiling is 10,000 pending events or 50 MiB serialized, whichever is
reached first. `LocalOutbox.metrics()` exposes pending count and bytes; enqueue throws
`OutboxCapacityError` when full and preserves existing queued events. The caller must surface
backpressure and retry once the bridge reconnects and drains the queue. Credentials should be
stored in the operating system credential store by the future pairing/CLI layer; do not put them
in this outbox or commit them to the repository.

The observer uses periodic Git status reconciliation for cross-platform behavior, not a
filesystem event journal. It recovers changes still present when it reconnects, but cannot
reconstruct edits that were made and reverted between polls or while the observer was stopped.
It requires the configured root to be the Git worktree root. Git's status command handles
repository `.gitignore` rules; additional generated path filters are maintained in the observer.

Pairing is initiated by a signed-in workspace surface using
`POST /api/v1/projects/{projectId}/bridges`; the returned credential is shown once and then
stored locally by the eventual installer or credential-store integration. The bridge itself
only receives that credential and its bridge/project IDs. The interface remains injectable so
protocol tests can use a fake transport and future agent adapters do not depend on HTTP details.
