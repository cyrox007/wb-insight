"""Хранение и уникальность подписи активной комбинации ТП."""

from alembic import op
import sqlalchemy as sa


revision = "a266cf4107e2"
down_revision = "a266cf4107e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("catalog_offers", sa.Column("variant_signature", sa.String(64), nullable=True))
    op.create_check_constraint(
        "ck_catalog_offers_variant_signature", "catalog_offers",
        "variant_signature ~ '^[0-9a-f]{64}$'",
    )
    op.create_index(
        "uq_catalog_offers_active_variant_signature", "catalog_offers",
        ["product_id", "variant_signature"], unique=True,
        postgresql_where=sa.text(
            "status = 'active' AND deleted_at IS NULL AND variant_signature IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_offers IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM catalog_offers WHERE variant_signature IS NOT NULL) THEN
                RAISE EXCEPTION 'Есть сохранённые подписи вариаций: откат схемы остановлен';
            END IF;
        END $$;
    """)
    op.drop_index("uq_catalog_offers_active_variant_signature", table_name="catalog_offers")
    op.drop_constraint("ck_catalog_offers_variant_signature", "catalog_offers", type_="check")
    op.drop_column("catalog_offers", "variant_signature")
