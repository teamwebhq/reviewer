"""Review our own commits, and count the pushes in a row that nobody asked for.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reviews", sa.Column("own_work", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "pull_requests",
        sa.Column("own_rounds", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("pull_requests", "own_rounds")
    op.drop_column("reviews", "own_work")
