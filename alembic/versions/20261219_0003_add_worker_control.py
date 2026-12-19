"""add worker_control pause flag

Revision ID: 20261219_0003
Revises: 20261218_0002
"""

from alembic import op
import sqlalchemy as sa

revision = "20261219_0003"
down_revision = "20261218_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "worker_control",
        sa.Column("control_id", sa.Integer(), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("control_id = 1", name="worker_control_singleton"),
        sa.PrimaryKeyConstraint("control_id", name="pk_worker_control"),
    )


def downgrade():
    op.drop_table("worker_control")
