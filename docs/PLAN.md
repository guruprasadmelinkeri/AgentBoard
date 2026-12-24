# MVP Implementation Roadmap

**Status: Approved roadmap — implementation modules 1–11 complete; pilot validation in progress.** Based on [the product MVP](product.md) and [the approved architecture](ARCHITECTURE.md). Repository observation, VS Code/Codex approval, isolated worktrees, GitHub PR creation, and linked artifacts are implemented. Final live-service and user-journey checks require configured PostgreSQL, OIDC/GitHub, VS Code/Codex, browser, and object storage environments; see [PROGRESS.md](PROGRESS.md) for verified results and limits.

## Current Progress

- Repository scaffold and initial interface contracts: complete.
- Module 1, foundation and developer setup: implemented; offline migrations pass through `0009_artifacts`. Live PostgreSQL migration verification remains unavailable locally because Docker/PostgreSQL server binaries are unavailable. CI includes a PostgreSQL service and online migration step.
- Module 2, identity, teams, and project access: implemented; local PostgreSQL and real-provider round-trip verification remain pending. OIDC stays configurable and application membership remains authoritative.
- Module 3, existing GitHub repository linking: implemented; real GitHub app installation/provider and live PostgreSQL verification remain pending.
- Module 4, durable activity and realtime: implemented; live PostgreSQL and browser-level realtime verification remain pending.
- Module 5, project discussion and decisions: implemented; live PostgreSQL and browser-level collaboration checks remain pending.
- Module 6, task management and context: implemented and reviewed.
- Module 7, bridge pairing and protocol: implemented; project-scoped credentials, heartbeat/task/event APIs, HTTPS transport, and durable outbox are integrated with VS Code.
- Module 8, repository observer and recovery: implemented and independently reviewed; tests cover payload bounds, secret redaction, path isolation, retries, and backpressure.
- Module 9, VS Code/Codex integration: implemented; approval is revision-bound, local Codex starts only after approval, and stale/reassigned runs stop.
- Module 10, task worktrees and GitHub PRs: implemented; explicit local confirmation commits/pushes only the task branch, and the board creates or reuses PRs without merging.
- Module 11, linked transcripts and artifacts: implemented; only explicitly linked transcript fragments upload, and artifact reads recheck membership.
- Module 12, pilot readiness and integrated validation: automated checks are complete. Live provider/database/browser/Codex/S3 journey verification remains blocked on environment configuration and services.

## Scope

Build the MVP with a FastAPI modular backend, Next.js frontend, PostgreSQL as the source of truth, and a local bridge plus VS Code extension for Codex and repository activity. Teams connect an existing GitHub repository. Humans create and scope tasks, a lead delegates to a team and selects an individual owner, and that owner approves execution in VS Code. The board carries discussion, agent updates, and configured-repository changes. Only explicitly linked agent sessions produce team-visible transcripts.

Out of scope: in-product brainstorming AI, phone approvals, priority scheduling, fine-grained permissions, automatic agent-to-agent execution, external chat integrations, and automatic code merging.

## Dependency Map

```mermaid
flowchart TD
    A[1. Foundation] --> B[2. Identity and project access]
    B --> C[3. GitHub repository linking]
    B --> D[4. Durable activity and realtime]
    C --> D
    C --> E[5. Discussion and decisions]
    D --> E
    E --> F[6. Task management and context]
    B --> F
    C --> F
    D --> G[7. Bridge pairing and protocol]
    B --> G
    C --> G
    F --> G
    G --> H[8. Repository observer and recovery]
    G --> I[9. VS Code and Codex integration]
    F --> I
    D --> I
    C --> J[10. Task worktrees and pull requests]
    I --> J
    G --> K[11. Linked transcripts and artifacts]
    I --> K
    B --> K
    H --> L[12. Pilot hardening and end-to-end validation]
    I --> L
    J --> L
    K --> L
```

After modules 1–4, discussion (5) and task management (6) can be developed alongside bridge-protocol design; bridge pairing itself needs the task contract from 6. Once bridge pairing is ready, repository observation (8) and Codex execution (9) can proceed in parallel. Pull requests and transcripts can also be built as separate tracks after their stated dependencies.

## Modules

### 1. Foundation and developer setup

**Work:** The FastAPI modular backend and Next.js application shells are present. Complete the PostgreSQL connection and migrations, configuration/secrets handling, API schema conventions, and local development and CI commands. Keep backend domains in one deployable service. No technology choice is prescribed for the local bridge or VS Code extension yet.

**Depends on:** None.

**Acceptance:** A clean checkout can start the backend and frontend locally; database migrations apply from scratch; health checks work; API contracts are documented; CI runs the selected format, lint, type, and test checks. The foundation is implemented; live PostgreSQL migration execution remains pending local infrastructure/CI verification.

**Tests to add:** Backend startup and health tests, migration smoke test, frontend build/smoke test, configuration validation tests.

### 2. Identity, teams, and project access

**Work:** Add user authentication, team membership, project membership, and authorization rules. MVP project activity is visible to project members; cross-team access is denied. Use configurable OIDC so a paid identity vendor does not need to be selected for the MVP.

**Depends on:** 1.

**Acceptance:** A user can create or join a team and access its projects. API calls, realtime subscriptions, and stored artifacts reject users outside the relevant team/project.

**Tests to add:** Authentication and session lifecycle, invitation and role checks, tenant isolation, and unauthorized artifact/WebSocket access when those modules exist.

### 3. Existing GitHub repository linking

**Work:** Let a team link an existing GitHub repository to a project through a team-scoped GitHub App installation. Store repository identity and authorization metadata; keep GitHub as code source of truth. Request only repository Metadata read permission for linking. When a project is linked or created, add the team's current members as project members so MVP team visibility is consistent; new team invitations also add project membership to existing team projects. Defer contents and pull-request write permissions to Module 10.

**Depends on:** 1 and 2.

**Acceptance:** An authorized team member can connect and identify a repository; repository access is scoped to that project; revoked or missing authorization is shown clearly.

**Tests to add:** GitHub authorization callback and scope tests, repository-to-team access tests, revoked-token behavior. Use mocked GitHub responses for automated tests.

### 4. Durable activity and realtime delivery

**Work:** Define normalized event types and stable IDs; persist state changes and activity transactionally; add an outbox, WebSocket delivery, event cursors, replay, and idempotent ingestion. Keep PostgreSQL as durable storage; do not add a separate event broker for the MVP.

**Depends on:** 1 and 2; use project/task references from 3 and 6 as they become available.

**Acceptance:** Persisted activity reaches connected clients; a reconnecting client can replay from its last cursor; retried events do not create duplicates; state changes are not broadcast before they are committed.

**Status:** Implemented with a PostgreSQL event log, project-scoped sequence and cursor replay, idempotent append service, authenticated project WebSocket subscriptions, origin validation, periodic membership/session rechecks, and a project activity feed. The bridge ingestion endpoint is intentionally deferred to Module 7; state-changing domain modules will append through this service.

**Tests to add:** Event ordering, transactional outbox, cursor/replay, duplicate delivery, retry, and disconnect/reconnect integration tests.

### 5. Project discussion and decisions

**Work:** Build project-level and task-level threads, messages, and durable decision records in the Next.js workspace. Keep external chat imports and an AI discussion participant out of scope.

**Depends on:** 1, 2, 3, and 4. Task-linked threads landed with Module 6 to avoid a temporary task model dependency.

**Acceptance:** Project members can discuss work, record decisions, and see new messages live and after reconnect. Decisions can be referenced by a task context bundle.

**Status:** Project-level threads, append-only messages, durable decisions with same-project supersession, and task-linked threads/context references are implemented. Members can access and post; each thread/message/decision write appends its corresponding activity event in the same transaction. Paginated APIs and load-more controls preserve history.

**Tests to add:** Membership and thread authorization, message persistence/replay, decision-reference behavior, frontend interaction tests.

### 6. Task management, delegation, and context

**Work:** Implement task fields (title, goal/scope, acceptance criteria, project, team, individual owner, status, context references) and state transitions: Draft, Ready, Awaiting Approval, In Progress, Needs Input, Review, Done, and Cancelled. A lead can delegate to a team, but an individual owner is required before local execution. Do not add priority-based blocking.

**Depends on:** 1, 2, 3, and 4; coordinate with 5 for task threads and decision references.

**Acceptance:** A lead can create and scope a task, delegate it to the team, set its individual owner, and track status. Invalid transitions and stale ownership updates are rejected. Agents can receive task details and relevant decisions/discussion without receiving the entire board or all transcripts.

**Status:** Implemented with task persistence, revision-checked mutations, team delegation and individual ownership, selected decision/thread context, task-linked discussions, transactional activity events, and TaskBoard UI. Module 9 alone can record approval and start execution. OpenAPI matches the implemented request/response shapes; final review is in progress.

**Tests to add:** Task validation and lifecycle tests, owner reassignment/stale version tests, permission checks, context selection tests, API/UI integration tests.

### 7. Bridge pairing and local protocol

**Work:** Define bridge enrollment, revocable member/project-scoped credentials, heartbeats, outbound connection, task delivery, event upload, version checks, and local durable outbox. The MVP uses a TypeScript bridge package hosted by the VS Code extension; a separate background process can host the same protocol later. The bridge must not expose an inbound shell or arbitrary remote filesystem access.

**Depends on:** 1, 2, 3, 4, and the task contract from 6.

**Acceptance:** A teammate can pair a local bridge to one project; the server can identify its owner and connection status; tasks remain queued while it is offline; credentials can be revoked; replay is idempotent.

**Tests to add:** Pairing/authentication, credential revocation, reconnect/outbox, duplicate event, stale task version, and project boundary tests.

### 8. Configured repository observer and recovery

**Work:** Monitor the configured project root and managed task worktrees independently of task/session start. Coalesce file events, associate branch/task/actor when known, apply Git ignore and generated-file filtering, scan/redact secret content before diff upload, and reconcile current Git status after reconnect.

**Depends on:** 3, 4, and 7.

**Acceptance:** Teammate and Codex edits in configured paths appear in the project activity feed without per-change approval; paths outside the configured root are not sent; rapid changes are grouped; ignored/generated files are filtered; offline-observed events replay without duplicates. Document that edits made while the observer is stopped and later reverted cannot be reconstructed.

**Tests to add:** Root boundary, ignore rules, generated files, secret redaction, event coalescing, local outbox/retry, reconnection reconciliation, and duplicate suppression.

### 9. VS Code approval and Codex adapter

**Work:** Build the VS Code extension approval surface and a Codex adapter behind a stable local interface. Confirm the supported Codex app-server or SDK path, task start/stop behavior, event stream, approval behavior, and session-link/transcript capabilities before committing to the integration. Approval is version-bound and must be recorded before execution starts.

**Depends on:** 4, 6, and 7. Can proceed in parallel with 8 once the bridge/event contracts are stable.

**Acceptance:** The assigned teammate sees the task in VS Code and must approve it before Codex starts. Only the assigned, current task on that teammate's bridge may start. Stale, reassigned, cancelled, or unapproved work does not run. Progress, questions, blockers, decisions, and results appear on the board.

**Tests to add:** Adapter contract tests with a fake Codex process, approval race/stale task tests, offline/revoke tests, update normalization tests, and an end-to-end local integration test against the supported Codex interface.

### 10. Task worktrees, branches, and GitHub pull requests

**Work:** Create an isolated branch and preferably a dedicated worktree for each approved task. Add pull request creation/status synchronization through the team's authorized GitHub connection. Never auto-merge. Direct teammate edits are reported but not automatically committed or pushed by the product.

**Depends on:** 3, 6, 7, and 9.

**Acceptance:** Concurrent tasks do not share a working tree; task changes are returned to the linked repository as a pull request; the PR points to the correct branch and repository; merge remains a human action; worktree cleanup and interrupted runs are recoverable.

**Tests to add:** Temporary Git repository tests, parallel worktree isolation, PR authorization and target tests, cleanup/recovery, and no-auto-merge tests.

### 11. Explicitly linked transcripts and large artifacts

**Work:** Add a VS Code action to link a session, store transcript/artifact content outside the relational database, keep metadata and authorization in PostgreSQL, and enforce team-wide MVP visibility. Unlinked sessions are not captured. Do not depend on hidden reasoning being available.

**Depends on:** 2, 4, 7, and 9; object storage configuration is required.

**Acceptance:** Only explicitly linked sessions are stored; linked transcripts and authorized diff artifacts are available to project members; unlinked sessions are absent; failed uploads retry safely; revoked project membership blocks subsequent access.

**Tests to add:** Link/unlink behavior, object-storage failure/retry, size handling, project access checks, secret redaction, and metadata/content consistency.

### 12. Pilot readiness and integrated validation

**Work:** Run the end-to-end user journey, security review, failure simulations, install/onboarding checks, and observability review. Confirm the sharing boundary during local-folder setup. Establish pilot measures for time spent relaying tasks and updates without inventing a numerical target before baseline data exists.

**Depends on:** 5 through 11.

**Acceptance:** A lead can discuss and delegate a task; the owner approves in VS Code; Codex runs locally; updates and configured-root activity reach the board; the owner returns changes through a PR; linked transcripts are visible to the team; offline and unauthorized cases fail safely.

**Tests to add:** Full workflow E2E, cross-team isolation, bridge offline/reconnect, stale approval, secret redaction, GitHub authorization, and install/upgrade smoke tests.

## Delivery Slices

1. **Collaboration slice:** Modules 1–6 deliver team/project setup, discussion, decisions, and scoped task delegation.
2. **Agent slice:** Modules 7 and 9 deliver bridge pairing, VS Code approval, Codex execution, and board updates. This is the first critical end-to-end proof.
3. **Repository visibility slice:** Module 8 reports direct and agent-made changes from the configured project root with recovery and redaction.
4. **Code return and transcript slice:** Modules 10 and 11 deliver isolated task work, pull requests, and explicitly linked transcripts.
5. **Pilot slice:** Module 12 validates the workflow, boundaries, and operational recovery with pilot teams.

Repository visibility is a core product requirement and must be included before a paid pilot, even if its implementation begins in parallel with the Codex integration.

## Risks and Decisions to Resolve Before Relevant Modules

- **Codex integration surface:** Validate app-server/SDK support for approval, event streaming, and explicitly linked session capture before module 9. Do not depend on private extension internals.
- **GitHub permissions:** Choose GitHub App versus OAuth and define minimum read/write scopes before modules 3 and 10.
- **Local bridge packaging:** Choose process language, installation, update, and auto-start behavior before module 7; the architecture only fixes the boundary.
- **Team-visible diffs and transcripts:** Set secret scanning/redaction rules and storage retention before modules 8 and 11 transmit content.
- **Offline limits:** Local outbox and Git reconciliation recover observed events and current changed state, but cannot recreate edits missed while the bridge was stopped and later reverted.
- **Concurrent worktrees:** Define branch base selection, cleanup, and stale-branch handling before module 10.

## Test Strategy

Add automated tests alongside each module: FastAPI unit/integration tests, Next.js component/interaction checks, bridge protocol and filesystem tests, mocked GitHub/Codex adapter tests, and a small number of end-to-end workflow tests. Prioritize authorization boundaries, approval races, idempotent event replay, offline recovery, path isolation, secret redaction, and no-auto-merge behavior. There is no existing test framework or application code, so exact tools and commands are implementation decisions. No tests have been run for this documentation-only plan.
