# Work Snapshot

**Checkpoint:** 2026-12-24  
**State:** Paused at the user's request. Feature implementation is complete through Modules 1–11. Module 12 automated validation is complete; live deployment/pilot checks remain.

## Completed

- FastAPI modular backend and Next.js workspace: identity/OIDC, teams/invitations, project/GitHub links, durable activity/realtime, discussions/decisions, tasks/context, bridge pairing/approval, artifacts, and pull request creation.
- TypeScript local bridge package hosted in the VS Code extension: outbound transport, durable outbox, configured-root/task-worktree observation, bounded/redacted repository events, isolated worktrees, revision-safe retry, and explicit publish confirmation.
- VS Code/Codex adapter: board-mediated approval before local execution, progress/blocker updates, stale-run checks, explicit transcript linking, private artifact upload, and visible transcript queue backpressure.
- Deployment guides: [`docs/deployment.md`](docs/deployment.md) for Vercel + Render + Supabase, and [`docs/supabase.md`](docs/supabase.md) for DB, Alembic, and private artifact storage. Supabase S3 compatibility is configurable to omit its unsupported SSE request header.
- [`PROJECT_OVERVIEW.md`](PROJECT_OVERVIEW.md), roadmap, interfaces, architecture, and this snapshot updated.

## Verification

- API: 29 tests passed; Ruff passed; offline Alembic SQL generated through `0009_artifacts`.
- Local bridge: 16 tests passed, including secret redaction, backpressure, task worktree retry/revision, and publish confirmation.
- VS Code extension: typecheck passed; 3 test files passed, including transcript queue capacity reporting.
- Web: typecheck and production build passed.
- OpenAPI YAML parsed (37 paths); `git diff --check` passed.
- Module 8 observer and revision-resume changes received independent review. Transcript-capacity warning fix passed its test suite; final independent re-review after that last change is still pending.

## Remaining

- Configure and run against live PostgreSQL/Supabase, OIDC, GitHub App, Vercel, Render, and Supabase Storage.
- Exercise browser collaboration and a real Codex app-server session; Codex app-server remains experimental.
- Complete a paid-pilot style end-to-end journey and operational review. Edits made and reverted while VS Code is stopped cannot be reconstructed.
- Finish local commits for the current complete checkpoint. Commit `f81ed01` already records the reviewed local bridge observer/worktree slice. No remote push or deployment has occurred.

## Resume From Here

1. Re-run the final read-only review on the transcript queue capacity warning fix.
2. Commit the remaining implementation, Supabase compatibility, and deployment documentation as a local checkpoint.
3. Follow [`docs/deployment.md`](docs/deployment.md) and [`docs/supabase.md`](docs/supabase.md) when the user is ready to configure providers; do not deploy without explicit instruction.
