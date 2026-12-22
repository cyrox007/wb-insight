"""Локальное дерево категорий и назначения товаров."""

from alembic import op
import sqlalchemy as sa

revision = "a267cf4107e5"
down_revision = "a266cf4107e4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "catalog_categories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_kind", sa.String(20), server_default="seller", nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("slug", sa.String(128), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.UniqueConstraint("user_id", "id", name="uq_catalog_categories_owner_id"),
        sa.UniqueConstraint("user_id", "slug", name="uq_catalog_categories_slug"),
        sa.ForeignKeyConstraint(("user_id", "account_kind"), ("users.id", "users.account_kind"),
                                name="fk_catalog_categories_seller"),
        sa.ForeignKeyConstraint(("user_id", "parent_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                                name="fk_catalog_categories_parent"),
        sa.CheckConstraint("account_kind = 'seller'", name="ck_catalog_categories_seller"),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_catalog_categories_self"),
        sa.CheckConstraint("btrim(name) <> '' AND btrim(slug) <> ''", name="ck_catalog_categories_text"),
        sa.CheckConstraint("version > 0 AND sort_order >= 0", name="ck_catalog_categories_version"),
    )
    op.create_index("ix_catalog_categories_tree", "catalog_categories", ["user_id", "parent_id", "sort_order", "id"])
    op.create_table(
        "catalog_product_categories",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), primary_key=True),
        sa.Column("category_id", sa.Uuid(), primary_key=True),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
                                name="fk_catalog_pc_product"),
        sa.ForeignKeyConstraint(("user_id", "category_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                                name="fk_catalog_pc_category"),
    )
    op.create_index("uq_catalog_pc_primary", "catalog_product_categories", ["user_id", "product_id"],
                    unique=True, postgresql_where=sa.text("is_primary"))
    op.create_index("ix_catalog_pc_category", "catalog_product_categories", ["user_id", "category_id", "product_id"])


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT EXISTS (SELECT 1 FROM catalog_categories)")).scalar():
        raise RuntimeError("Нельзя удалить непустой справочник категорий")
    op.drop_table("catalog_product_categories")
    op.drop_table("catalog_categories")
