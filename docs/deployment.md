# Deployment Guide

This guide uses **Supabase for PostgreSQL and private artifact storage, Render for FastAPI, and Vercel for Next.js**. It does not require AWS. Keep the API and web app on HTTPS and place them on subdomains of the same domain, such as `api.example.com` and `app.example.com`. The web app uses credentialed cookies with `SameSite=Lax`; unrelated default domains such as `*.vercel.app` and `*.onrender.com` are cross-site and can prevent browser sessions from working.

## 1. Prepare Supabase

Create a Supabase project, choose a database region near Render, and follow [supabase.md](supabase.md) to run Alembic migrations and optionally configure a private Storage bucket. Keep database and S3 credentials on the API service only.

## 2. Deploy FastAPI to Render

Create a Render **Web Service** from the repository. Set **Root Directory** to `apps/api`, **Build Command** to `pip install .`, and **Start Command** to:

```sh
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

Set the health check path to `/api/v1/health`. Use Render’s pre-deploy command for schema changes when available:

```sh
alembic upgrade head
```

Run migrations once before the new API version receives traffic. Do not run migrations independently in every worker at application startup.

Set these Render environment variables:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Supabase SQLAlchemy/asyncpg URL from [supabase.md](supabase.md) |
| `SESSION_SECRET` | A unique random secret, for example `python -c 'import secrets; print(secrets.token_urlsafe(48))'` |
| `SESSION_COOKIE_SECURE` | `true` |
| `WEB_ORIGIN` | Exact Vercel custom origin, e.g. `https://app.example.com` |
| `OIDC_DISCOVERY_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_ISSUER` | Your OIDC provider values |
| `OIDC_REDIRECT_URI` | `https://api.example.com/api/v1/auth/callback` |
| `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY` | GitHub App settings; private key stays in Render secrets |
| `GITHUB_CALLBACK_URI` | `https://api.example.com/api/v1/github/app/callback` |
| `AGENTBOARD_ARTIFACT_BUCKET`, `AGENTBOARD_ARTIFACT_ENDPOINT`, `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Supabase Storage S3 settings if using artifact storage; details in [supabase.md](supabase.md) |
| `AGENTBOARD_ARTIFACT_SSE` | Empty for Supabase Storage; keep `AES256` for AWS S3 |

Register the exact callback URLs with the OIDC provider and GitHub App. Do not copy `.env.example` values into production. Store all credentials in the platform’s encrypted environment-variable manager.

## 3. Deploy Next.js to Vercel

Import the same Git repository as a separate Vercel project. Set **Root Directory** to `apps/web`, keep access to files outside the root enabled for the npm workspace, and use:

```sh
npm ci --prefix ../..
npm run build:web --prefix ../..
```

Vercel’s monorepo settings allow a project to select a subdirectory as its root; see [Vercel monorepos](https://vercel.com/docs/monorepos). Set the Vercel environment variable:

```text
NEXT_PUBLIC_API_BASE_URL=https://api.example.com
```

Attach `app.example.com` to Vercel and `api.example.com` to Render. Configure DNS and TLS through the providers, then set the matching callback and `WEB_ORIGIN` values above. Vercel can also deploy FastAPI as a Python function, including ASGI WebSockets, but the separate Render service keeps this repository’s persistent FastAPI deployment path straightforward; see [Vercel’s FastAPI guide](https://vercel.com/docs/frameworks/backend/fastapi) and [WebSocket limits/reconnect guidance](https://vercel.com/docs/functions/websockets).

## 4. Smoke-check the deployment

1. Open `https://api.example.com/api/v1/health`; expect `{"status":"ok"}`.
2. Sign in from `https://app.example.com`; verify the callback returns to the web app and the session remains authenticated on refresh.
3. Create a team, invite a second test account, and confirm project membership boundaries.
4. Link a GitHub repository, pair VS Code, approve a small task, and verify board progress.
5. Confirm repository changes appear while the extension is active, link a Codex session, and verify a private transcript artifact can be read by a project member.
6. Push a task branch only after the VS Code confirmation, then create its pull request from the board. Do not test against a production repository without an explicit test project.

## Deployment References

- [Render FastAPI deployment](https://render.com/docs/deploy-fastapi)
- [Vercel monorepos](https://vercel.com/docs/monorepos)
- [Vercel FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi)
- [Vercel WebSockets](https://vercel.com/docs/functions/websockets)
- [Supabase database connections](https://supabase.com/docs/guides/database/connecting-to-postgres)
