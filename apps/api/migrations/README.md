# Database migrations

Alembic is configured for asynchronous PostgreSQL migrations with the `DATABASE_URL` setting. The current baseline migration creates no product tables. Add domain tables and forward-only migrations as roadmap modules introduce persistence. See module 1 in [`docs/PLAN.md`](../../../docs/PLAN.md).

From `apps/api/`, apply migrations with:

```sh
alembic upgrade head
```

The configured database must be available first. Local PostgreSQL setup is documented in the root [`README.md`](../../../README.md).
