# Repository Guidelines

## Project Structure & Module Organization

- `apps/api/`: FastAPI modular monolith; backend domain modules belong under `app/domains/`.
- `apps/api/migrations/`: Alembic migrations for PostgreSQL. The current baseline is intentionally empty.
- `apps/web/`: Next.js App Router frontend.
- `apps/local-bridge/` and `apps/vscode-extension/`: reserved for the local bridge and VS Code approval extension. Their implementation languages are not selected yet.
- `contracts/openapi.yaml`: draft HTTP API contract. `docs/INTERFACES.md` describes realtime, bridge, and agent-adapter boundaries.
- `docs/`: product requirements, architecture, interfaces, and implementation roadmap.

Keep API business logic out of route handlers and UI components. Preserve the modular-monolith boundary in the backend. Do not implement features beyond the approved roadmap without updating the product and interface contracts.

## Build, Test, and Development Commands

- `npm install`: install the Next.js workspace dependencies.
- `npm run dev:web`: run the frontend development server.
- `npm run build:web`: build the frontend.
- `npm run typecheck:web`: type-check the frontend.
- `cd apps/api && python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"`: install the backend and development tools in a virtual environment.
- `cd apps/api && uvicorn app.main:app --reload`: run the FastAPI server.
- `cd apps/api && alembic upgrade head`: apply migrations to the configured PostgreSQL database.
- `cd apps/api && python -m pytest`: run backend tests.
- `cd apps/api && python -m ruff check .`: lint backend Python files.

The API exposes health, configurable OIDC login/session, team membership/invitations, team project listing, and GitHub App repository-linking routes. Discussion, durable activity, tasks, bridges, and artifacts are not implemented yet. Alembic migrations are in `apps/api/migrations/versions/`; add tests with each roadmap module and document canonical commands as implementation evolves.

## Coding Style & Naming Conventions

Use Python type hints and clear snake_case names in the backend. Use TypeScript and PascalCase React components in the frontend. Keep files and directories descriptively named in lowercase where practical. Treat the OpenAPI document as the HTTP contract; regenerate or update consumer types from it instead of hand-maintaining duplicate schemas.

## Testing Guidelines

The API tests cover foundation, identity/session behavior, team invitations, and membership authorization. Add focused tests alongside each roadmap module, especially for authorization boundaries, task approval races, event replay, repository path limits, and secret redaction. Run the relevant checks before opening a pull request.

## Commit & Pull Request Guidelines

Git history currently contains only `Initial commit`, so no established commit-message convention can be inferred. Use short, imperative commit subjects (for example, `Add project setup guide`). Pull requests should explain the change and its validation, link related issues when applicable, and include screenshots for user-facing visual changes.

## Security & Configuration

Do not commit credentials, private keys, or local environment files. Keep secrets in environment variables or an approved secret store, and document required configuration with safe example values.
