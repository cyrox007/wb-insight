"""Preserve the previous observation timestamp on real WB price changes."""

from alembic import op
import sqlalchemy as sa


revision = "d357fca41125"
down_revision = "c29d48a6e701"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "wb_price_history",
        sa.Column("previous_observed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("wb_price_history", "previous_observed_at")
