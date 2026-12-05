"""Allow partial synthetic weekly settlement without inventing unknown charges."""

import sqlalchemy as sa
from alembic import op

revision = "d7b13ee74f92"
down_revision = "a6c315e43982"
branch_labels = None
depends_on = None

TABLE = "wb_finance_report_summaries"
UNOBSERVED = (
    "avg_sale_percent",
    "paid_acceptance_sum",
    "deduction_sum",
    "penalty_sum",
    "additional_payment_sum",
    "cashback_amount_sum",
    "cashback_discount_sum",
    "cashback_commission_change_sum",
)


def _amount_type(name: str):
    return sa.Numeric(10, 4) if name == "avg_sale_percent" else sa.Numeric(18, 2)


def upgrade() -> None:
    for name in UNOBSERVED:
        op.alter_column(TABLE, name, existing_type=_amount_type(name), nullable=True)
    op.add_column(TABLE, sa.Column("demo_wb_commission_sum", sa.Numeric(18, 2), nullable=True))


def downgrade() -> None:
    # Не удаляем единственное наблюдение комиссии и не подменяем неизвестное нулями.
    present = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM wb_finance_report_summaries WHERE demo_wb_commission_sum IS NOT NULL)"
    )).scalar_one()
    if present:
        raise RuntimeError("Cannot downgrade while synthetic weekly summaries exist")
    for name in reversed(UNOBSERVED):
        op.alter_column(TABLE, name, existing_type=_amount_type(name), nullable=False)
    op.drop_column(TABLE, "demo_wb_commission_sum")
