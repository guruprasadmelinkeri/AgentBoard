# AgentBoard

AgentBoard is a collaborative workspace for teams coordinating tasks and local coding agents. Read the [product brief](docs/product.md), [architecture](docs/ARCHITECTURE.md), [interface contracts](docs/INTERFACES.md), and [approved implementation roadmap](docs/PLAN.md).

## Repository layout

- `apps/api/`: FastAPI modular monolith.
- `apps/web/`: Next.js App Router frontend.
- `apps/local-bridge/`: reserved local companion-process boundary; language is not selected.
- `apps/vscode-extension/`: reserved VS Code approval and session-linking boundary.
- `contracts/openapi.yaml`: partial HTTP contract; identity/team routes are implemented and later product routes are proposals.
- `docs/`: product, architecture, interfaces, roadmap, and progress.

## Local development

### Prerequisites

- Node.js 20.9 or newer and npm.
- Python 3.11 or newer.
- Docker Compose for local PostgreSQL.

### Start PostgreSQL

Copy `.env.example` to `.env`, then start the local database:

```sh
docker compose up -d db
```

The Compose service binds PostgreSQL to `127.0.0.1` and uses development-only credentials from `.env`. Never reuse those credentials outside local development.

### Start the API

```sh
cd apps/api
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

The API exposes health, identity/team, and GitHub repository linking routes under `/api/v1`. Apply database migrations with `alembic upgrade head` before using them. To enable sign-in, set `OIDC_DISCOVERY_URL`, `OIDC_CLIENT_ID`, and `OIDC_CLIENT_SECRET` in `.env`, and register `http://localhost:8000/api/v1/auth/callback` as the provider callback. The provider remains configurable; no identity vendor is selected.

For GitHub linking, configure `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `GITHUB_APP_PRIVATE_KEY`. Register `http://localhost:8000/api/v1/github/app/callback` as the GitHub App callback and enable user authorization during installation. Request repository Metadata read access only. Do not commit the private key or other credentials.

### Start the web app

From the repository root:

```sh
npm ci
npm run dev:web
```

The Next.js workspace entry is available at `http://localhost:3000`. Set `WEB_ORIGIN` to the frontend origin and use `NEXT_PUBLIC_API_BASE_URL` if the API is not at `http://localhost:8000`.

## Checks

From the repository root:

```sh
npm run typecheck:web
npm run build:web
```

For backend checks after installing the API development extras:

```sh
cd apps/api
python -m ruff check .
python -m pytest
```

Task, discussion, bridge, activity, and artifact operations in the contract remain proposals. Do not treat them as implemented endpoints.
