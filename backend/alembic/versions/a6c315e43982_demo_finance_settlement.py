"""Preserve unobserved payment schedule and bank settlement for demo summaries."""

import sqlalchemy as sa
from alembic import op


revision = "a6c315e43982"
down_revision = "f86d0232ad91"
branch_labels = None
depends_on = None

COLUMNS = ("payment_schedule", "bank_payment_sum")


def upgrade() -> None:
    for name in COLUMNS:
        op.alter_column("wb_finance_report_summaries", name, existing_type=sa.Numeric(18, 2), nullable=True)


def downgrade() -> None:
    # Let PostgreSQL reject downgrade if it would replace an unknown settlement.
    for name in reversed(COLUMNS):
        op.alter_column("wb_finance_report_summaries", name, existing_type=sa.Numeric(18, 2), nullable=False)
