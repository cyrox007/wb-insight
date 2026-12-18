"""Явный упорядоченный выбор осей вариации для карточки."""
from alembic import op
import sqlalchemy as sa


revision = "a266cf4107e1"
down_revision = "a266cf4107e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_catalog_attr_axis_contract", "catalog_attribute_definitions",
        ["user_id", "id", "is_variant_axis"],
    )
    op.create_table(
        "catalog_product_variant_axes",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), primary_key=True),
        sa.Column("attribute_id", sa.Uuid(), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("axis_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_pva_owner_product",
        ),
        sa.ForeignKeyConstraint(
            ("user_id", "attribute_id", "axis_enabled"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id",
             "catalog_attribute_definitions.is_variant_axis"),
            name="fk_catalog_pva_axis_definition",
        ),
        sa.UniqueConstraint("user_id", "product_id", "position", name="uq_catalog_pva_position"),
        sa.CheckConstraint("position >= 0", name="ck_catalog_pva_position"),
        sa.CheckConstraint("axis_enabled", name="ck_catalog_pva_enabled"),
    )
    op.create_index("ix_catalog_pva_definition", "catalog_product_variant_axes", ["user_id", "attribute_id"])


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_product_variant_axes IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM catalog_product_variant_axes) THEN
                RAISE EXCEPTION 'Выбранные оси карточек не пусты: откат схемы остановлен';
            END IF;
        END $$;
    """)
    op.drop_table("catalog_product_variant_axes")
    op.drop_constraint("uq_catalog_attr_axis_contract", "catalog_attribute_definitions", type_="unique")
