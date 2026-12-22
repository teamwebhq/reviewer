"""Remember fixes that people asked for, besides those of findings.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("origin", sa.String(32)))


def downgrade() -> None:
    op.drop_column("findings", "origin")
