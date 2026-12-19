"""add delivery_date to orders

Revision ID: 20261218_0002
Revises: 20261216_0001
"""

from alembic import op
import sqlalchemy as sa

revision = "20261218_0002"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "orders",
        sa.Column("delivery_date", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("orders", "delivery_date")
