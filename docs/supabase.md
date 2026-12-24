# Supabase Database and Storage Setup

AgentBoard uses SQLAlchemy with `asyncpg` and Alembic. Supabase provides the managed PostgreSQL database and can optionally host private transcript artifacts through its S3-compatible Storage API. The FastAPI backend remains the authorization layer; the browser must never receive the database password or Storage S3 keys.

## Create the PostgreSQL Project

1. Create a Supabase project and database password. Keep the project ref and password available in a password manager.
2. In **Connect**, copy the actual connection host, username, port, and database name. Do not construct the pooler hostname by hand. Percent-encode reserved characters in the password before putting it in a URL.
3. Use a **direct** database connection for a persistent API when the host can reach Supabase over IPv6. If the API host is IPv4-only, use the **session pooler**. Supabase documents the direct, session, and transaction modes in [Connect to Postgres](https://supabase.com/docs/guides/database/connecting-to-postgres).

For AgentBoard, the URL has this shape (replace values with those from the dashboard):

```text
postgresql+asyncpg://postgres:<encoded-password>@db.<project-ref>.supabase.co:5432/postgres?sslmode=require
```

For the session pooler, use the dashboard’s pooler host and its `postgres.<project-ref>` username, usually on port `5432`:

```text
postgresql+asyncpg://postgres.<project-ref>:<encoded-password>@<pooler-host>:5432/postgres?sslmode=require
```

Set the selected URL as `DATABASE_URL` on Render. Use the `postgresql+asyncpg` scheme so SQLAlchemy selects the installed driver. Connections should require TLS; Supabase describes `sslmode=require` and stronger certificate verification in its connection guide.

## Apply AgentBoard Migrations

The repository’s schema is managed by **Alembic** in `apps/api/migrations/versions`. Supabase CLI `db push` reads `supabase/migrations`, which this repository does not use; do not use it to apply AgentBoard’s current schema. From `apps/api`, run the Alembic migration once before starting the new API deployment:

```sh
alembic upgrade head
```

For a local one-off migration, set `DATABASE_URL` in the shell or use the deployment platform’s pre-deploy command. Before pointing at an existing non-empty database, back it up and inspect its schema. Do not run Alembic concurrently from every API instance. The current head is `0009_artifacts`.

The transaction pooler is intended for serverless connections and has session-state/prepared-statement limitations. This repository’s default engine is sized for a persistent FastAPI service, so use Render with the direct connection or session pooler for this deployment path. If moving FastAPI to a serverless runtime such as Vercel, first configure and test small SQLAlchemy pools and the `asyncpg`/SQLAlchemy prepared-statement caches against Supabase transaction mode; Supabase documents `statement_cache_size=0` for `asyncpg` transaction connections.

## Optional Private Transcript Storage

The API can use its local private filesystem store during development or an S3-compatible store for hosted artifacts. To use Supabase Storage:

1. Create a **private** bucket in Storage.
2. In **Storage → Configuration → S3**, enable the S3 protocol and generate an access key and secret. These server keys can access all buckets and bypass Storage RLS, so only put them in the FastAPI service’s secret manager.
3. Copy the endpoint and region shown by Supabase. Prefer the direct Storage hostname for the S3 endpoint when available.
4. Set these Render variables:

```text
AGENTBOARD_ARTIFACT_BUCKET=<private bucket name>
AGENTBOARD_ARTIFACT_ENDPOINT=https://<project-ref>.storage.supabase.co/storage/v1/s3
AWS_REGION=<region shown in S3 settings>
AWS_ACCESS_KEY_ID=<server-side S3 access key>
AWS_SECRET_ACCESS_KEY=<server-side S3 secret>
AGENTBOARD_ARTIFACT_SSE=
```

Supabase’s S3-compatible endpoint does not support the `x-amz-server-side-encryption` request header; leave `AGENTBOARD_ARTIFACT_SSE` empty so AgentBoard omits it. Keep the bucket private. AgentBoard checks project membership before returning artifact bytes and does not send Storage credentials or public object URLs to the browser. See [Supabase S3 compatibility](https://supabase.com/docs/guides/storage/s3/compatibility) and [S3 authentication](https://supabase.com/docs/guides/storage/s3/authentication).

## Verify and Maintain

- Open the API health route and confirm it responds before testing sign-in.
- Link a Codex session explicitly and upload a small transcript artifact; verify the board can read it and a non-member cannot.
- Keep database backups and test restore procedures before production schema changes.
- Rotate the database password and S3 access keys through Supabase, then update Render’s secrets and redeploy.
- Keep Supabase connection details and generated secrets out of Git, browser environment variables, issue reports, and screenshots.

## References

- [Supabase database connections and pooler modes](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [Supabase S3 compatibility](https://supabase.com/docs/guides/storage/s3/compatibility)
- [Supabase S3 authentication](https://supabase.com/docs/guides/storage/s3/authentication)
- [Supabase migration workflow](https://supabase.com/docs/guides/local-development/cli-workflows)
