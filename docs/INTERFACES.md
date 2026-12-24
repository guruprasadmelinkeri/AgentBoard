# Interface Contracts

**Status: Implemented MVP contract.** The canonical HTTP contract is [`contracts/openapi.yaml`](../contracts/openapi.yaml). Identity, GitHub linking/PRs, activity/realtime, discussion/decisions, tasks/context, bridge pairing/events/approval, and artifacts are implemented. The TypeScript local-bridge package is hosted by the VS Code extension in this IDE-first MVP; the observer runs while the extension is active and reconciles current Git status after restart. See [`PLAN.md`](PLAN.md) for external pilot-validation limits.

## HTTP API

- Base path: `/api/v1`.
- Product authentication uses a configurable OpenID Connect provider. No specific identity vendor is selected. The backend validates the OIDC response and creates an internal user keyed by the provider issuer and subject; provider tokens are not application authorization claims.
- OIDC uses authorization code flow with PKCE. OAuth state and nonce are kept in a separate signed cookie. The browser session cookie is HttpOnly and SameSite=Lax; only a SHA-256 hash of its random opaque token is stored in PostgreSQL. Unsafe session-authenticated methods require the configured web Origin. Production must set `SESSION_COOKIE_SECURE=true` and a random `SESSION_SECRET`.
- The application database is the authority for team and project membership and roles. Every API request, realtime subscription, and artifact read must check current membership. Revoking membership takes effect on subsequent authorization checks.
- Team owners/admins can create single-use bearer invitations stored by hash and expiring after seven days. The full token is returned once and can be shared with the intended teammate. Acceptance creates a regular team membership and project memberships for existing projects in that team; project creation must add all current team members as project members.
- GitHub linking uses a GitHub App installation restricted to repositories selected by the team. Initial repository permission is Metadata: read only; do not request contents or pull-request write access until Module 10. Installation callbacks must validate state and prove the installation belongs to the authorizing GitHub user; never trust the callback's `installation_id` by itself.
- If an organization requires an account administrator to approve an installation request, the callback reports that pending state and the team admin retries linking after approval.
- Keep the GitHub App private key and client secret in deployment configuration. Persist installation/repository identifiers and status, never installation access tokens. Mint short-lived tokens only when calling GitHub, scoped to the selected installation/repository. Mark links unavailable after uninstall, suspension, or repository access removal and provide a reconnect path.
- Module 10 creates pull requests with `POST /api/v1/projects/{project_id}/tasks/{task_id}/pull-request` and `{ taskRevision, headBranch, title, body }`. The server targets the linked repository’s default branch and creates or returns the existing PR for that same head/base. It requires the assigned task owner or project lead and a current InProgress/Review task revision. The GitHub App needs `Pull requests: write` in addition to `Metadata: read`; if permission is not granted, the route returns a reconnect/permission error. The local bridge/user must explicitly push the branch before requesting the PR; the API does not commit, push, or merge. The response contains the PR number, URL, title, state, head, and base branch.
- JSON request and response bodies follow the OpenAPI schemas. Generate frontend types from that contract when client generation is introduced.
- Errors should use a consistent JSON envelope with a stable machine-readable `code`, a safe `message`, and an optional `requestId`. Final error schema is pending.
- Task approval is revision-bound. Approval means “start this task”; it does not approve or merge the resulting code.
- Bridge event ingestion is idempotent by `eventId`: a retry with identical content returns its original sequence/cursor, while reuse with different content is rejected.
- The server derives the event actor from the authenticated user or bridge. Never trust a client-supplied actor identifier for authorization or attribution.
- Activity events are append-only rows in PostgreSQL. Each project has a strictly increasing sequence; this persisted event log is both the durable outbox and replay source. Broadcast is attempted only after commit, and reconnect replay recovers missed broadcasts. No external message broker is required for the MVP.
- `GET /api/v1/activity?projectId=…&after=…&limit=…` returns ascending sequence order (default 100, maximum 200). `after` is an opaque project-scoped cursor. `nextCursor` points after the last returned event, is null for an empty page, and `hasMore` signals additional rows. Reject malformed or cross-project cursors. Clients deduplicate by `eventId` and advance only to the returned cursor.
- Module 5 discussions are project-scoped, with task-linked threads supported by Module 6. External chat imports and an AI discussion participant are out of scope. Current project membership is required for every thread, message, and decision read or write. Members may create threads, append messages, and record decisions. Messages and decisions are append-only; corrections are represented as new records.
- Threads use `GET/POST /api/v1/projects/{projectId}/threads`; messages use `GET/POST /api/v1/threads/{threadId}/messages`; decisions use `GET/POST /api/v1/projects/{projectId}/decisions`. List endpoints accept `limit` (default 100, maximum 100) and zero-based `offset` (default 0), and return `{ items, nextOffset, hasMore }`. Items have stable creation-time/ID ordering; clients pass `nextOffset` to fetch the next page. Message bodies and decision text/rationale are limited to 10,000 characters; thread and decision titles are limited to 200.
- Creating a thread, message, or decision writes its row and corresponding `discussion.thread_created`, `discussion.message`, or `decision.recorded` activity event in the same transaction. The event log drives live delivery and reconnect replay. The server supplies the actor from the authenticated session. A decision may supersede a prior decision only within the same project; the earlier decision remains in history. `decision.recorded` payloads include `decisionId` and nullable `supersedesId`.
- Module 6 tasks use project-scoped ownership; team identity is derived from the project. Team owners/admins or project leads may create, scope, and assign tasks; assigned owners may update execution status. Tasks use Draft, Ready, AwaitingApproval, InProgress, NeedsInput, Review, Done, and Cancelled. An owner is required before AwaitingApproval, and only the later Module 9 approval flow may enter InProgress. Mutations require `expectedRevision`; stale revisions return 409. Revision increments for scope, owner, status, or selected context changes.
- Task create/update fields are `title`, `goal`, string `acceptanceCriteria`, and nullable `ownerId`; task responses add project, status, revision, creator, and timestamps. Task context returns only the selected decision summaries and thread messages. Replacing context returns the updated task. Task statuses use TitleCase names as defined in OpenAPI.
- Task context contains at most 10 explicit same-project decision references and 5 thread references. The context endpoint returns the task and selected references, with at most the latest 5 messages per thread and each message limited to 2,000 characters; it must not include all project history. Task-level threads belong to the same project and use the existing thread-message API. Task changes and activity events are transactional.

## Realtime Event Envelope

The proposed WebSocket connection path is `/api/v1/realtime`; it is intentionally documented here rather than represented as an HTTP operation in OpenAPI. Authenticate the connection with the application session, then check current project membership for every subscription. Membership in the database is authoritative: recheck it before delivering queued/replayed batches and close or reject a subscription when membership is revoked. A reconnect must authenticate and authorize again.

Client subscribes with `{ "type": "subscribe", "projectId": "uuid", "after": "opaque-cursor-or-null" }`. The server replays persisted events after that project cursor in ascending sequence order, then continues with live events. Replay and live delivery use the same durable log and cursor ordering, so a client can resume without relying on in-memory socket history. An omitted cursor starts at the current tail; clients that fetched state before subscribing should refresh it after the `subscribed` acknowledgement to close the fetch-to-subscribe gap. An invalid or cross-project cursor returns a subscription error. The client may send `{ "type": "ack", "projectId": "uuid", "cursor": "opaque-cursor" }` as an advisory checkpoint; the server does not persist it, so clients must retain and send their own last processed cursor when reconnecting. Events may be delivered more than once; clients deduplicate by `eventId`.

```json
{
  "eventId": "uuid",
  "projectId": "uuid",
  "taskId": null,
  "actorId": "uuid-or-null",
  "eventType": "task.progress",
  "occurredAt": "RFC3339 timestamp",
  "sequence": 42,
  "cursor": "opaque-project-cursor",
  "payload": {}
}
```

`sequence` is strictly increasing and never reused within a project. `eventId` is globally unique and stable across ingestion retries. Store the event before sending it to sockets; a failed broadcast does not lose the event because clients can replay from their last acknowledged cursor. Do not expose events to a socket after its current project membership check fails.

Initial event families: `task.created`, `task.assigned`, `task.approval_recorded`, `task.execution_start_failed`, `task.status_changed`, `task.pull_request_created`, `agent.progress`, `agent.question`, `agent.blocker`, `agent.session_linked`, `agent.session_unlinked`, `repository.change`, `artifact.uploaded`, `discussion.thread_created`, `discussion.message`, and `decision.recorded`. Thread/message payloads identify their project resource; decision payloads identify the decision and nullable superseded decision. Payloads must not contain credentials. Large transcripts/diffs should be stored as private artifacts and referenced by authorized IDs, not embedded in event messages.

## Local Bridge Contract

The local bridge package is hosted by the VS Code extension and makes outbound authenticated HTTPS calls; the server does not open inbound ports or gain arbitrary shell/filesystem access. Pairing at `POST /api/v1/projects/{projectId}/bridges` requires a signed-in project member and returns a one-time bearer credential scoped to that member and project. Only its SHA-256 hash is stored. A project member can list bridge metadata; the bridge owner or project lead can revoke a bridge. A bridge reports its protocol version and last cursor in a heartbeat; the API returns tasks assigned to that bridge's owner in `AwaitingApproval`. Offline tasks remain in that state and are returned again on the next poll.

Proposed client messages:

- `bridge.hello`: bridge identity, member/project binding, protocol version, last acknowledged cursor.
- `bridge.heartbeat`: connection health and current configured project root identifier (never raw secrets).
- `activity.append`: normalized repository or agent event with stable `eventId`; retries with identical payload are accepted as duplicates and receive the original cursor, while conflicting reuse is rejected.
- `task.approval`: owner, task ID, task revision, and bridge ID; the server records approval before execution is allowed.
- `task.result`: normalized progress, question, blocker, or completion event.

Proposed server messages:

- `bridge.ready`: authenticated project binding and current replay cursor.
- `task.offered`: task metadata/context reference for the assigned member; this is a notification, not permission to execute.
- `activity.ack`: accepted event ID and cursor.
- `task.cancelled` / `task.revised`: invalidates stale local work; the bridge must revalidate before starting.

The bridge approves a task through `POST /api/v1/bridges/{bridgeId}/tasks/{taskId}/approval` using its bearer credential and the offered `taskRevision`. The server checks that the bridge is active, the task belongs to the bridge project and member, the owner is still assigned, the task is still `AwaitingApproval`, and the revision matches. It records `TaskApproval`, increments the task revision, changes status to `InProgress`, and appends `task.approval_recorded` plus `task.status_changed` in one transaction. A stale, reassigned, cancelled, revoked, or already-approved task is rejected. The bridge must not start Codex until this call succeeds.

While execution is active, `GET /api/v1/bridges/{bridgeId}/tasks/{taskId}` rechecks ownership, project, status, and revision. The extension stops the local run if ownership is lost, the task leaves `InProgress`, or the revision changes. If local startup definitively fails before a Codex turn begins, `POST /api/v1/bridges/{bridgeId}/tasks/{taskId}/execution-start-failed` may return that approved revision to `AwaitingApproval` with a new revision and activity records. Ambiguous failures after a turn-start request remain visible for human inspection and must not trigger automatic retry.

Explicit session links use `POST /api/v1/bridges/{bridgeId}/sessions/link` and `POST /sessions/unlink`. Transcript uploads through `POST /api/v1/bridges/{bridgeId}/artifacts` are accepted only while the matching link is active. Uploads have stable event IDs, checksums, and a 5 MB limit; repeated matching submissions return the original artifact. `GET /api/v1/artifacts/{artifactId}` checks current project membership on every read. Objects remain private in S3-compatible storage (or the local private development store); unlinking stops future capture but does not delete prior artifacts. Internal hidden reasoning is not scraped or promised as available.

Delivery is at least once. The bridge queues observed events locally while offline and replays them with the same event IDs after reconnect. The server persists each accepted event in PostgreSQL before returning its acknowledgement; PostgreSQL is the durable outbox/replay store, with no external broker in the MVP. If the observer was stopped and files were subsequently reverted, intermediate edits cannot be reconstructed.

## Repository Activity

The configured project root is the sharing boundary. Observe teammate and agent edits independent of whether a board task or a linked session initiated them. Coalesce rapid filesystem notifications into readable updates. Include changed paths and a summary; upload diff content only after ignore filtering and secret scanning/redaction. Report unassociated changes as project activity. Explicit session linking controls transcript capture only, not repository observation.

## Codex Adapter Boundary

Keep agent-specific operations behind a local adapter interface. The proposed capability surface is:

- `startTask(task, context, workspace) -> runId`
- `cancelRun(runId)`
- `subscribe(runId) -> progress | question | blocker | result | approval-required events`
- `linkSession(sessionId, taskId?) -> linked transcript stream`, only when the selected Codex integration exposes it and the teammate explicitly links the session.

The adapter must not start work until the server has recorded the assigned teammate’s approval for the current task revision. Codex app-server is the initial adapter because it exposes a documented local JSON-RPC lifecycle, streamed events, and approval handling; probe the installed CLI version/capabilities and keep the adapter replaceable. Current Codex app-server is described as experimental, so unsupported or changed capabilities must fail closed and remain visible as a pilot limitation. Do not rely on private VS Code extension internals or scrape hidden reasoning. Other coding agents can implement the same conceptual boundary later.

## Compatibility and Change Policy

Keep the HTTP and event contracts versioned. Changes to required fields or event semantics require a contract update and coordinated backend/frontend/bridge changes. Add optional fields compatibly where possible. The local bridge uses TypeScript/Node and outbound HTTP polling in protocol version 1; the VS Code extension owns interactive approvals while the bridge owns transport and local work. Task team ownership is derived from the project; `teamId` is therefore not duplicated in a project-scoped task request. The final error envelope and artifact storage configuration remain implementation details to verify before pilot.
