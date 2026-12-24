# Work Snapshot

**Checkpoint:** 2026-12-24  
**State:** Resumed at 2026-12-24 11:09 UTC. Work must pause at 11:39 UTC. Feature implementation is complete through Modules 1–11; local integrated validation is complete. Pause at the stated deadline and preserve the final state here.

## Completed

- FastAPI modular backend and Next.js workspace: identity/OIDC, teams/invitations, project/GitHub links, durable activity/realtime, discussions/decisions, tasks/context, bridge pairing/approval, artifacts, and pull request creation.
- TypeScript local bridge package hosted in the VS Code extension: outbound transport, durable outbox, configured-root/task-worktree observation, bounded/redacted repository events, isolated worktrees, revision-safe retry, and explicit publish confirmation.
- VS Code/Codex adapter: board-mediated approval before local execution, progress/blocker updates, stale-run checks, explicit transcript linking, private artifact upload, and visible transcript queue backpressure.
- Deployment guides: [`docs/deployment.md`](docs/deployment.md) for Vercel + Render + Supabase, and [`docs/supabase.md`](docs/supabase.md) for DB, Alembic, and private artifact storage. Supabase S3 compatibility is configurable to omit its unsupported SSE request header.
- [`PROJECT_OVERVIEW.md`](PROJECT_OVERVIEW.md), roadmap, interfaces, architecture, and this snapshot updated.

## Verification

- API: 30 tests passed; Ruff passed; offline Alembic SQL generated through `0009_artifacts`.
- Local bridge: 16 tests passed, including secret redaction, backpressure, task worktree retry/revision, and publish confirmation.
- VS Code extension: typecheck passed; 3 test files passed, including transcript queue capacity reporting.
- Web: typecheck and production build passed.
- OpenAPI YAML parsed (37 paths); `git diff --check` passed. Supabase storage config test verifies SSE can be disabled.
- Module 8 observer and revision-resume changes received independent review. Transcript capacity handling was re-read: it preserves the queued items, reports overflow to the user and board, and clears the warning latch after an upload retry restores capacity.

## Remaining

- Configure and run against live PostgreSQL/Supabase, OIDC, GitHub App, Vercel, Render, and Supabase Storage.
- Exercise browser collaboration and a real Codex app-server session; Codex app-server remains experimental.
- Complete a paid-pilot style end-to-end journey and operational review. Edits made and reverted while VS Code is stopped cannot be reconstructed.
- **P1 found by final review and fixed:** bridge task offers now require/serialize `ownerId`; OpenAPI and the local protocol agree, and the bridge route regression checks the owner. `tests/test_bridges.py` passes (3); independent final re-review found no remaining task-offer/approval blocker.
- No hosted provider or deployment smoke checks have run. Live Postgres, provider credentials, browser E2E, and a real Codex app-server session remain unavailable.
- The user identified the intended GitHub account as `guruprasadmelinkeri`; `origin` already targets `guruprasadmelinkeri/AgentBoard`. The local GitHub CLI credential for that account is invalid. A push attempt failed because this environment could not resolve `github.com`; no push occurred. Previously pushed commits: `f81ed01`, `23d0e1d`, `83ed8a3`. OwnerId fix is local commit `c390656`.
- Current uncommitted local edits: `apps/api/tests/test_config.py`, `docs/PROGRESS.md`, and `snapshot.md`. No services have been deployed.

## Resume From Here

1. At resume, refresh GitHub authentication for `guruprasadmelinkeri` and retry publishing the local branch/checkpoint when network access works.
2. Commit or otherwise preserve the current uncommitted test and progress updates locally.
3. Live provider setup and deployment still need working provider credentials, domains, and target projects; no hosted deployment has been performed.
