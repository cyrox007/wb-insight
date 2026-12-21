"""Квитанции идемпотентности подтверждения осей каталога."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "a266cf4107e4"
down_revision = "a266cf4107e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_variant_axis_receipts",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), primary_key=True),
        sa.Column("idempotency_key", sa.Uuid(), primary_key=True),
        sa.Column("command_digest", sa.String(64), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_axis_receipt_owner_product",
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_variant_axis_receipts IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM catalog_variant_axis_receipts) THEN
                RAISE EXCEPTION 'Есть сохранённые квитанции осей: откат схемы остановлен';
            END IF;
        END $$;
    """)
    op.drop_table("catalog_variant_axis_receipts")
