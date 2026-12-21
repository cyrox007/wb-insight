"""Явное разрешение переопределять обычную характеристику у ТП."""

from alembic import op
import sqlalchemy as sa


revision = "a266cf4107e3"
down_revision = "a266cf4107e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "catalog_attribute_definitions",
        sa.Column("allow_offer_override", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_attribute_definitions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM catalog_attribute_definitions WHERE allow_offer_override) THEN
                RAISE EXCEPTION 'Настроены разрешения переопределения: откат схемы остановлен';
            END IF;
        END $$;
    """)
    op.drop_column("catalog_attribute_definitions", "allow_offer_override")
