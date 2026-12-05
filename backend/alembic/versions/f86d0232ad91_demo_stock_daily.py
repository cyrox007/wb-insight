"""Store fixture daily stock separately from current Wildberries stock."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "f86d0232ad91"
down_revision = "d357fca41125"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "demo_stock_daily",
        sa.Column("installation_id", postgresql.UUID(), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("nm_id", sa.Integer(), nullable=False),
        sa.Column("stock_end", sa.Integer(), nullable=False),
        sa.CheckConstraint("stock_end >= 0", name="ck_demo_stock_daily_nonnegative"),
        sa.ForeignKeyConstraint(
            ["installation_id"], ["demo_installations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("installation_id", "snapshot_date", "nm_id"),
    )


def downgrade() -> None:
    op.drop_table("demo_stock_daily")
