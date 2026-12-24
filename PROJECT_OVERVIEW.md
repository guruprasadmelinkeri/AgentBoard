# Project Overview

AgentBoard is a shared workspace for small teams to discuss work, record decisions, delegate scoped tasks, and coordinate local coding agents. The MVP uses a FastAPI modular monolith, a Next.js web app, PostgreSQL, a TypeScript local bridge package hosted by the VS Code extension, and an existing GitHub repository. Implementation modules 1–11 are present; Module 12 final pilot validation is in progress.

## Implemented Functionality

### Workspace and Project Setup

Sign in through a configured OIDC provider, create teams, invite teammates, and link an existing repository through a GitHub App. Membership is checked on each project request. GitHub credentials are short lived and not persisted; the app uses repository metadata and pull request permissions.

### Discussion, Decisions, and Tasks

Project members can brainstorm in paginated discussion threads and record durable decisions, including supersession links. Project leads manually create and scope tasks, assign an individual owner, choose relevant context, and move tasks through valid states. Task edits use revisions to reject stale changes. Activity and realtime updates keep the project board current. Task creation is human-driven; an AI brainstorming participant is not implemented.

### VS Code and Local Repository Flow

Pair a bridge from the project board, paste the one-time setup JSON into **AgentBoard: Configure Bridge**, and choose the local repository root. The extension stores the credential in VS Code SecretStorage and starts the repository observer. Ignore rules and generated-file filters apply; diff content is bounded and secret-scanned, while events queue locally during outages.

Use **Review Tasks** to inspect scope/context and approve a current task revision. The extension creates an isolated task worktree and starts local Codex only after the API records approval. Progress and blockers are sent to the board. **Review and Publish Task Branch** shows changed paths and a diff summary; a separate modal confirmation commits and pushes only that task branch. Create the pull request from the board; merges remain a human action.

Use **Link Codex Session** to explicitly enable transcript upload. Only output received after server confirmation is queued and stored as a private artifact. Unlinking stops new capture and discards queued content. The board authorizes artifact reads against current project membership.

## How It Works

The API stores identity, project, task, approval, discussion, activity, bridge, and artifact metadata in PostgreSQL. State changes and activity events are committed together. Clients replay durable events by cursor and use WebSockets for live updates. The extension uses an outbound authenticated bridge transport; the server cannot open local ports or issue remote shell commands. Large transcript content is stored in private filesystem development storage or S3-compatible storage, not in database rows.

The running API currently expects PostgreSQL. SQLite is used by automated tests with temporary in-memory databases; persistent SQLite startup and migrations are not integrated. Until PostgreSQL is available, the full app cannot use SQLite as a drop-in local database.

## Run and Verify Locally

Install web dependencies with `npm install`; use `npm run dev:web`, `npm run typecheck:web`, and `npm run build:web`. For the API, install `apps/api` with `pip install -e ".[dev]"`, configure settings, then use `uvicorn app.main:app --reload`. Run API checks from `apps/api` with `./.venv/bin/pytest -q` and `./.venv/bin/ruff check .`. Run `npm test --prefix apps/local-bridge` and `npm test --prefix apps/vscode-extension` for local and IDE code.

## Remaining Validation and Limits

Automated checks currently pass: API (30 tests), local bridge (16 tests), VS Code extension (3 test files), web typecheck/build, Ruff, OpenAPI YAML parsing, and offline Alembic SQL through `0009_artifacts`. Live PostgreSQL, OIDC/GitHub provider round trips, browser collaboration, Supabase S3 credentials, and a real Codex app-server session have not been exercised in this environment. Codex app-server remains experimental. Edits made and reverted while the extension is stopped cannot be reconstructed. Fine-grained transcript permissions, phone approval, AI brainstorming, and automatic agent-to-agent execution are deferred.

## Deployment Guides

[deployment.md](docs/deployment.md) describes a Vercel web app, Render FastAPI service, and Supabase-hosted database/storage setup using custom same-site domains. [supabase.md](docs/supabase.md) covers PostgreSQL connection modes, Alembic migrations, private transcript storage, and its S3 compatibility setting. These are operator guides only; no hosted services have been configured or deployed.
