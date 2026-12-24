"""Add team GitHub App installations and linked repository metadata."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_github_link"
down_revision: str | None = "0002_identity_access"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "github_installations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id", sa.Uuid(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("account_login", sa.String(200), nullable=False),
        sa.Column("account_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column(
            "created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("team_id", name="uq_github_installations_team_id"),
        sa.UniqueConstraint("installation_id", name="uq_github_installations_installation_id"),
    )
    op.add_column("projects", sa.Column("github_repository_id", sa.BigInteger(), nullable=True))
    op.add_column("projects", sa.Column("github_full_name", sa.String(300), nullable=True))
    op.add_column("projects", sa.Column("github_default_branch", sa.String(255), nullable=True))
    op.add_column("projects", sa.Column("github_status", sa.String(32), nullable=True))
    op.create_unique_constraint(
        "uq_projects_github_repository_id", "projects", ["github_repository_id"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_projects_github_repository_id", "projects", type_="unique")
    op.drop_column("projects", "github_status")
    op.drop_column("projects", "github_default_branch")
    op.drop_column("projects", "github_full_name")
    op.drop_column("projects", "github_repository_id")
    op.drop_table("github_installations")
