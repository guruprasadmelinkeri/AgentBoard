# Proposed MVP Architecture

**Status: Approved MVP architecture; modules 1–11 are implemented.** This design is based on [the product MVP](product.md). The VS Code extension hosts the TypeScript local-bridge package for the initial IDE slice; repository observation therefore runs while VS Code is active and reconciles current Git status on restart. A separately installed background bridge process is not part of this MVP slice. See [the roadmap](PLAN.md) and [execution status](PROGRESS.md) for validation limits.

## Technology Preference

Use **FastAPI for all backend services and APIs** and **Next.js for the frontend**. Keep the MVP backend as a modular monolith rather than splitting it into separate services; background processing should follow the same Python/FastAPI backend stack. The initial scaffold uses these frameworks but contains no product workflows.

## Overview

Use a central collaboration service as the authority for team, project, task, approval, discussion, and activity records. The VS Code extension hosts the local bridge package for the configured project folder. It maintains outbound transport, reports file activity, and routes approved tasks to the local Codex integration. GitHub remains the code host and pull request system.

```mermaid
flowchart LR
    UI[Workspace web app] <--> API[Central collaboration service]
    IDE[VS Code extension + local bridge package] <-->|Outbound authenticated connection| API
    BR <--> CODEX[Codex adapter]
    BR <--> REPO[Configured repo and task worktrees]
    API <--> DB[(PostgreSQL: state and activity)]
    API <--> BLOB[(Private object storage: transcripts and large diffs)]
    API <--> GH[GitHub: repo and pull requests]
```

## Central Collaboration Service

Start with a **modular monolith**: one deployable service with clear modules for identity and teams, projects and GitHub links, tasks and approvals, discussion and decisions, bridge connections, and activity delivery. This keeps operations simple while the product is unvalidated; module boundaries leave room to split services later.

Use PostgreSQL as the source of truth for team membership, project links, task state, approval records, board threads/messages, decisions, bridge registrations, and a durable activity feed. Store normal discussion and small structured agent updates in the database. Keep large diffs and explicitly linked transcripts in private object storage; store their metadata and access references in PostgreSQL.

Treat task state as ordinary transactional data, not as a reconstruction from messages. Append normalized activity events in the same transaction as state changes, then publish them through a transactional outbox or equivalent durable queue. A single real-time gateway can use WebSockets for live board and bridge updates. Each event has a stable ID and project sequence/cursor so reconnecting clients can replay missed events. WebSockets provide immediacy; the database and replay path provide durability. A separate streaming platform is unnecessary for the MVP.

### Core records

- **Team / Member:** workspace tenant and its authenticated participants.
- **Project:** team-owned GitHub repository and registered local project roots.
- **Task:** title, goal and scope, acceptance criteria, owner, target project, status, and context references.
- **Approval / AgentRun:** approving member, target bridge, task version, run state, and timestamps.
- **Thread / Message / Decision:** project or task discussion, with decisions available as reusable context.
- **ActivityEvent:** stable event ID, sequence, actor, project, optional task/run, event type, timestamp, and payload or object reference.
- **BridgeConnection:** member, project, device identity, heartbeat, last acknowledged sequence, and revocable credentials.
- **LinkedTranscript:** explicitly linked session, linking member, associated task when known, and private object reference.

## Local Bridge and VS Code

Keep two local components with separate responsibilities:

1. A **VS Code extension** displays tasks for the signed-in teammate, presents execution approvals, shows agent questions and status, and lets the teammate explicitly link a Codex session for transcript capture.
2. The **local bridge package** provides authenticated outbound transport, task/agent event delivery, repository observation, and a durable outbox during outages. For the IDE-first MVP, VS Code hosts this package and starts/stops observation with the extension. Avoid inbound ports and remote shell access; the central service must not browse or execute arbitrary commands on a teammate's machine. A background companion process can later host the same package without changing the protocol.

Keep the **Codex adapter** behind a stable interface for task start, approval response, progress events, cancellation, and linked-session transcript events where the supported integration exposes them. For Codex, evaluate the documented app-server interface first because it supports persistent conversations, streamed events, and approval handling; use the SDK where a simpler managed task lifecycle fits better. Avoid depending on private VS Code extension internals. The official [Codex platform integration guidance](https://developers.openai.com/blog/codex-as-a-platform) describes these integration choices; confirm exact local setup, supported events, and version behavior during implementation planning.

The local bridge and adapter boundary is the platform-independence seam. Other agents can later provide their own adapters without changing the central task, activity, and discussion model.

## Task, Context, and Code Flow

1. A lead creates and scopes a task, delegates it to a team, and identifies an individual owner before local execution. The owner must have a connected bridge and project mapping.
2. The service stores the task and emits a durable assignment event. If the owner's bridge is offline, the task remains queued for that owner; never reroute it automatically.
3. The bridge presents the task in VS Code. Approval is tied to the current task version and owner. Only after the approval is recorded does the bridge start Codex. Before acting, the bridge revalidates ownership and status so stale queued work cannot execute after reassignment or cancellation.
4. Construct a task context package from its scope, acceptance criteria, target repository, relevant project decisions, and linked discussion. Do not send the full board or all transcripts by default. Agents post questions and requests for additional context to the task thread.
5. Normalize agent progress, decisions, blockers, questions, and results into activity events. Store a linked transcript separately only when the teammate explicitly links that session. A session link controls transcript capture; it does not control repository change reporting.
6. For approved task work, create a dedicated branch and preferably a separate Git worktree. The bridge observes both the normal configured worktree and its managed task worktrees. Return task changes through a GitHub pull request; humans review and merge. Direct teammate edits are reported but are not automatically committed or pushed by the product.

Suggested task states are **Draft → Ready → Awaiting Approval → In Progress → Needs Input / Review → Done**, with **Cancelled** available for stopped work. Keep project discussion and task discussion as board threads; attach durable decisions to the project or task so they can be included selectively in context.

## Repository Activity and Recovery

The configured project root is the explicit sharing boundary. The bridge observes changes made by either Codex or the teammate, independent of whether work began on the board. Coalesce rapid filesystem events into readable updates containing actor when known, changed paths, branch/task association when known, and a concise summary. Offer diff detail for review rather than creating one board event per keystroke or save. Unassociated work appears as project activity.

Respect Git ignore rules and exclude Git metadata, dependency caches, and generated build output from routine activity. Because MVP activity and linked transcripts are team-visible, apply secret scanning/redaction before transmitting diff contents; paths and change metadata can still be reported when content is withheld. The configured folder itself is the one-time opt-in—do not add a prompt for every file change.

Use stable IDs and idempotent ingestion for activity events. Persist unsent events in a local outbox and retry after reconnect; reconcile current Git status periodically so the board can recover the current changed-file state if a filesystem notification was missed. The service persists events before broadcasting and clients replay from their last acknowledged sequence. If the bridge was stopped while edits occurred and files were later reverted, no watcher can reconstruct every intermediate edit; guarantee recovery of observed events and current state, not an exact history of unobserved edits.

## Security and Access Boundaries

- Authenticate workspace users and check team/project membership for every API request, event subscription, transcript, and diff fetch. MVP visibility is team-wide within a project; it is not public across teams.
- Give each bridge a revocable credential scoped to its member and configured project. Use encrypted transport and do not include GitHub credentials or local secrets in activity events.
- Keep GitHub authorization in the central service for repository metadata and PR status, with the narrowest repository access needed. Use the teammate's approved local Git configuration for local operations where appropriate.
- Use a **GitHub App** for team repository linking. GitHub Apps provide fine-grained permissions, while OAuth's `repo` scope includes broad read/write access to public and private repositories ([GitHub OAuth scopes](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps)). The app installation is restricted to repositories selected by the team; Module 3 asks only for repository Metadata read access. Validate callback state and verify the installation belongs to the authorizing GitHub user; GitHub warns against trusting a setup URL's `installation_id` alone ([GitHub setup URL](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-setup-url)). Store installation/repository IDs, keep the app private key in deployment secrets, and mint short-lived installation tokens on demand without persisting them. Add contents and pull-request write permissions only in Module 10 if required.
- Limit the bridge to the configured root and managed task worktrees. The server sends task data and receives events; it does not get arbitrary filesystem or shell access.
- Apply secret scanning/redaction before uploading diff content. This adds implementation work and can have false positives, but unfiltered team-wide diffs could expose credentials or private files.

## Architectural Tradeoffs and Risks

| Choice | Benefit | Cost or risk |
|---|---|---|
| Modular monolith and PostgreSQL | Simple deployment, transactional task state and durable activity | Activity volume may eventually require partitioning or a dedicated event service |
| WebSockets plus persisted replay | Timely updates with reliable reconnect behavior | More moving parts than polling; still requires idempotency and cursor handling |
| Companion bridge plus VS Code extension | Folder observation can continue when the editor is closed; extension owns the approval UI | More installation and lifecycle complexity than an extension alone |
| Per-task branch and worktree | Parallel task edits have separate working trees and are easier to attribute | Worktree cleanup, stale base branches, and task-local environment setup need handling |
| Metadata-first activity with guarded diffs | Keeps the board useful while reducing sensitive content exposure | Redaction and filtering can hide useful context or require user follow-up |
| Explicit transcript linking | Captures useful sessions without collecting every local conversation | Session discovery and transcript access depend on Codex's supported integration surface |
| GitHub App installation | Team-scoped repository selection and fine-grained permissions | Requires app registration and an installation authorization flow; some organizations restrict app installs |
| Central task authority with local event outbox | Clear ownership and safe recovery after brief disconnections | A bridge offline for extended periods cannot deliver live approvals or observe unrecorded intermediate edits |

## MVP Acceptance Criteria

- Team members see authorized project discussion, tasks, approvals, and activity; one team's data is inaccessible to another.
- A lead can delegate a scoped task to a team and set an individual owner; only that owner's connected bridge can start it after recorded approval.
- Offline bridges leave tasks queued and replay locally recorded updates after reconnect without duplicate board events. Reassigned or cancelled stale tasks do not start.
- Codex progress and questions appear on the board; only explicitly linked Codex sessions produce team-visible transcripts.
- Configured-root changes made by Codex or directly by a teammate appear as project activity, with diffs protected by ignore handling and secret redaction.
- Task changes use an isolated branch/worktree and return through a GitHub pull request for human review.

## Deferred

AI brainstorming or task creation, phone approval, fine-grained transcript permissions, external chat integrations, automatic agent-to-agent execution, automatic architectural impact detection, multi-region availability, and high-volume event infrastructure remain outside this MVP architecture.
