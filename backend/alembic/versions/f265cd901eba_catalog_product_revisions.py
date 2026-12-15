"""Неизменяемые версии товаров локального каталога."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "f265cd901eba"
down_revision = "f265bc801dea"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_product_revisions",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_product_revisions_owner_product",
        ),
        sa.CheckConstraint("version > 0", name="ck_catalog_product_revisions_version"),
    )
    op.execute(
        """CREATE FUNCTION reject_catalog_product_revision_change() RETURNS trigger
           LANGUAGE plpgsql AS $$
           BEGIN
               RAISE EXCEPTION 'История версий товара неизменяема' USING ERRCODE = '23514';
           END;
           $$"""
    )
    op.execute(
        """CREATE TRIGGER trg_catalog_product_revisions_append_only
           BEFORE UPDATE OR DELETE OR TRUNCATE ON catalog_product_revisions
           FOR EACH STATEMENT EXECUTE FUNCTION reject_catalog_product_revision_change()"""
    )


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_product_revisions IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN
           IF EXISTS (SELECT 1 FROM catalog_product_revisions) THEN
               RAISE EXCEPTION 'История версий каталога не пуста: откат схемы остановлен';
           END IF;
           END $$"""
    )
    op.drop_table("catalog_product_revisions")
    op.execute("DROP FUNCTION reject_catalog_product_revision_change()")
