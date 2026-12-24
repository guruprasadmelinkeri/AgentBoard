# AgentBoard

AgentBoard is a shared workspace for small teams to discuss work, record decisions, assign tasks, and coordinate local coding agents. The MVP has a FastAPI backend, a Next.js web app, a TypeScript bridge inside a VS Code extension, and GitHub repository linking.

## What works

- OIDC sign-in, teams, invitations, project membership, and GitHub repository linking (with provider configuration).
- Project discussions, recorded decisions, task creation/assignment, task revisions, and activity updates.
- Bridge pairing from the board, VS Code task review and approval, local Codex start after server approval, repository observation, isolated task worktrees, and progress/blocker reporting.
- Explicit Codex session linking for transcript uploads, private artifact reads, human-confirmed branch publishing, and board-side pull request creation.

Tasks are created and scoped by humans. The MVP does not include an AI brainstorming participant, automatic agent-to-agent approval, or phone approval. Codex app-server support is experimental.

## Run locally

The API currently expects PostgreSQL. **Persistent SQLite is not wired into app startup or Alembic migrations**; SQLite is used for automated tests only. Start the provided local database first:

```sh
cp .env.example .env
docker compose up -d db
```

Install and start the API:

```sh
cd apps/api
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Configure OIDC and GitHub App values in the root `.env` to use sign-in and repository linking. Start the web app from the repository root:

```sh
npm install
npm run dev:web
```

The web app runs at `http://localhost:3000`; the API runs at `http://localhost:8000`.

## Verify

```sh
npm run typecheck:web
npm run build:web
npm test --prefix apps/local-bridge
npm test --prefix apps/vscode-extension
```

From `apps/api`, run `./.venv/bin/pytest` and `./.venv/bin/ruff check .`. The current local suite passes: 30 API tests, 16 bridge tests, 3 VS Code test files, web typecheck/build, and Ruff. Live provider, PostgreSQL, browser, storage, and Codex end-to-end checks remain to be done.

## Project docs

- [Product requirements](docs/product.md)
- [Architecture](docs/ARCHITECTURE.md)
- [API and agent contracts](docs/INTERFACES.md)
- [Implementation roadmap and status](docs/PLAN.md) and [progress](docs/PROGRESS.md)
- [Project overview](PROJECT_OVERVIEW.md)
- [Deployment guide](docs/deployment.md) and [Supabase guide](docs/supabase.md)
