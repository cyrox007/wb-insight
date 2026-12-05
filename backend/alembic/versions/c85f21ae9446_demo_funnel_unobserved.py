"""Allow the synthetic product funnel to omit unobserved cohort metrics."""

import sqlalchemy as sa
from alembic import op

revision = "c85f21ae9446"
down_revision = "f2be381c74a5"
branch_labels = None
depends_on = None

TABLE = "wb_sales_funnel_daily"
TYPES = {
    "buyout_count": sa.Integer(),
    "buyout_sum": sa.Numeric(18, 2),
    "buyout_percent": sa.Numeric(10, 4),
    "add_to_cart_conversion": sa.Numeric(10, 4),
    "cart_to_order_conversion": sa.Numeric(10, 4),
    "add_to_wishlist_count": sa.Integer(),
}


def upgrade() -> None:
    for name, kind in TYPES.items():
        op.alter_column(TABLE, name, existing_type=kind, nullable=True)


def downgrade() -> None:
    # Не записываем фиктивные нули вместо отсутствующих данных.
    for name, kind in reversed(TYPES.items()):
        op.alter_column(TABLE, name, existing_type=kind, nullable=False)
