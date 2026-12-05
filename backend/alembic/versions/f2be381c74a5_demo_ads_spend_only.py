"""Allow unobserved ad metrics to remain null for spend-only demo rows."""

import sqlalchemy as sa
from alembic import op

revision = "f2be381c74a5"
down_revision = "d7b13ee74f92"
branch_labels = None
depends_on = None

TABLE = "wb_advertising_stats"
COUNTS = ("views", "clicks", "added_to_cart", "orders", "canceled", "shks")


def upgrade() -> None:
    for name in COUNTS:
        op.alter_column(TABLE, name, existing_type=sa.Integer(), nullable=True)
    op.alter_column(TABLE, "orders_amount", existing_type=sa.Numeric(15, 2), nullable=True)


def downgrade() -> None:
    # Не превращаем неизвестные счётчики и суммы в фиктивные нули.
    op.alter_column(TABLE, "orders_amount", existing_type=sa.Numeric(15, 2), nullable=False)
    for name in reversed(COUNTS):
        op.alter_column(TABLE, name, existing_type=sa.Integer(), nullable=False)
