"""Отдельные товары и торговые предложения локального каталога."""

from alembic import op
import sqlalchemy as sa


revision = "f265bc801dea"
down_revision = "d265ea7341bc"
branch_labels = None
depends_on = None


def _lifecycle_columns() -> tuple:
    return (
        sa.Column("status", sa.String(10), server_default="draft", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )


def upgrade() -> None:
    op.create_table(
        "catalog_products",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_kind", sa.String(20), server_default="seller", nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(255), server_default="", nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("brand", sa.String(255)),
        sa.Column("manufacturer", sa.String(255)),
        *_lifecycle_columns(),
        sa.UniqueConstraint("user_id", "id", name="uq_catalog_products_owner_id"),
        sa.ForeignKeyConstraint(
            ("user_id", "account_kind"), ("users.id", "users.account_kind"),
            name="fk_catalog_products_seller",
        ),
        sa.CheckConstraint("account_kind = 'seller'", name="ck_catalog_products_seller"),
        sa.CheckConstraint(
            "kind IN ('simple', 'variable', 'fixed_bundle', 'variable_bundle')",
            name="ck_catalog_products_kind",
        ),
        sa.CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_catalog_products_status"),
        sa.CheckConstraint("version > 0", name="ck_catalog_products_version"),
    )
    op.create_table(
        "catalog_offers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("sku", sa.String(128), nullable=False),
        sa.Column(
            "sku_normalized", sa.String(128),
            sa.Computed("lower(btrim(sku, ' ' || chr(9) || chr(10) || chr(11) || chr(12) || chr(13)))",
                        persisted=True),
            nullable=False,
        ),
        *_lifecycle_columns(),
        sa.UniqueConstraint("user_id", "id", name="uq_catalog_offers_owner_id"),
        sa.UniqueConstraint("user_id", "sku_normalized", name="uq_catalog_offers_owner_sku"),
        sa.ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_offers_owner_product",
        ),
        sa.CheckConstraint("sku_normalized <> ''", name="ck_catalog_offers_sku"),
        sa.CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_catalog_offers_status"),
        sa.CheckConstraint("version > 0", name="ck_catalog_offers_version"),
    )
    op.create_index("ix_catalog_offers_owner_product", "catalog_offers", ["user_id", "product_id"])


def downgrade() -> None:
    # Не удаляем локальный ассортимент при откате приложения.
    op.execute("LOCK TABLE catalog_products, catalog_offers IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN
           IF EXISTS (SELECT 1 FROM catalog_products) OR EXISTS (SELECT 1 FROM catalog_offers) THEN
               RAISE EXCEPTION 'Локальный каталог не пуст: откат схемы остановлен';
           END IF;
           END $$"""
    )
    op.drop_table("catalog_offers")
    op.drop_table("catalog_products")
