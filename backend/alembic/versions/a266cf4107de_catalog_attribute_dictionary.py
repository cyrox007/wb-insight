"""Справочник характеристик продавца и его варианты значений."""

from alembic import op
import sqlalchemy as sa


revision = "a266cf4107de"
down_revision = "f265fa201ecb"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_attribute_definitions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_kind", sa.String(20), server_default="seller", nullable=False),
        sa.Column("slug", sa.String(128), nullable=False),
        sa.Column("type", sa.String(10), nullable=False),
        sa.Column("unit", sa.String(32)),
        sa.Column("required", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("multiple", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("allow_custom", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("is_variant_axis", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.UniqueConstraint("user_id", "id", name="uq_catalog_attribute_definitions_owner_id"),
        sa.UniqueConstraint("user_id", "slug", name="uq_catalog_attribute_definitions_owner_slug"),
        sa.ForeignKeyConstraint(
            ("user_id", "account_kind"), ("users.id", "users.account_kind"),
            name="fk_catalog_attribute_definitions_seller",
        ),
        sa.CheckConstraint("account_kind = 'seller'", name="ck_catalog_attribute_definitions_seller"),
        sa.CheckConstraint("slug = btrim(slug) AND slug <> ''", name="ck_catalog_attribute_definitions_slug"),
        sa.CheckConstraint(
            "type IN ('string', 'enum', 'number', 'boolean', 'color', 'date')",
            name="ck_catalog_attribute_definitions_type",
        ),
        sa.CheckConstraint(
            "NOT is_variant_axis OR NOT multiple", name="ck_catalog_attribute_definitions_axis_single",
        ),
    )
    op.create_table(
        "catalog_attribute_options",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("attribute_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(128), nullable=False),
        sa.Column("label", sa.String(255), nullable=False),
        sa.Column("color_hex", sa.String(7)),
        sa.UniqueConstraint("user_id", "attribute_id", "id", name="uq_catalog_attribute_options_owner_attr_id"),
        sa.UniqueConstraint("user_id", "attribute_id", "code", name="uq_catalog_attribute_options_owner_attr_code"),
        sa.ForeignKeyConstraint(
            ("user_id", "attribute_id"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id"),
            name="fk_catalog_attribute_options_owner_attribute",
        ),
        sa.CheckConstraint("code = btrim(code) AND code <> ''", name="ck_catalog_attribute_options_code"),
        sa.CheckConstraint("btrim(label) <> ''", name="ck_catalog_attribute_options_label"),
        sa.CheckConstraint(
            "color_hex IS NULL OR color_hex ~ '^#[0-9A-Fa-f]{6}$'",
            name="ck_catalog_attribute_options_color_hex",
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_attribute_definitions, catalog_attribute_options IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN
           IF EXISTS (SELECT 1 FROM catalog_attribute_definitions)
               OR EXISTS (SELECT 1 FROM catalog_attribute_options) THEN
               RAISE EXCEPTION 'Справочник характеристик не пуст: откат схемы остановлен';
           END IF;
           END $$"""
    )
    op.drop_table("catalog_attribute_options")
    op.drop_table("catalog_attribute_definitions")
