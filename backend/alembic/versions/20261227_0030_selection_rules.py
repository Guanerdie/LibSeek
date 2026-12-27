"""Opt-in automation rules. Existing deployments retain the same decisions."""
import sqlalchemy as sa

from alembic import op

revision = "20261227_0030"
down_revision = "20261023_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in (
        sa.Column("era_scores", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("scarcity_discount", sa.Float(), nullable=False, server_default="0"),
        sa.Column("verify_episode_ranges", sa.Boolean(), nullable=False, server_default=sa.false()),
    ):
        op.add_column("automation_policy", column)


def downgrade() -> None:
    for name in ("verify_episode_ranges", "scarcity_discount", "era_scores"):
        op.drop_column("automation_policy", name)
