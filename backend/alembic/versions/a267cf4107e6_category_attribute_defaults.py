"""Правила и типизированные значения по умолчанию категорий."""
from alembic import op
import sqlalchemy as sa


revision = "a267cf4107e6"
down_revision = "a267cf4107e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_category_attribute_rules",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("category_id", sa.Uuid(), primary_key=True),
        sa.Column("attribute_id", sa.Uuid(), primary_key=True),
        sa.Column("required", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(("user_id", "category_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                                name="fk_catalog_car_category"),
        sa.ForeignKeyConstraint(("user_id", "attribute_id"), ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id"),
                                name="fk_catalog_car_attribute"),
    )
    op.create_index("ix_catalog_car_attribute", "catalog_category_attribute_rules", ["user_id", "attribute_id"])
    op.create_table(
        "catalog_category_attribute_values",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("category_id", sa.Uuid(), primary_key=True),
        sa.Column("attribute_id", sa.Uuid(), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True, server_default="0"),
        sa.Column("value_type", sa.String(10), nullable=False),
        sa.Column("multiple", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("option_id", sa.Uuid()),
        sa.Column("value_text", sa.String(512)),
        sa.Column("value_number", sa.Numeric()),
        sa.Column("value_boolean", sa.Boolean()),
        sa.Column("value_date", sa.Date()),
        sa.ForeignKeyConstraint(
            ("user_id", "category_id"), ("catalog_categories.user_id", "catalog_categories.id"),
            name="fk_catalog_cav_owner_category",
        ),
        sa.ForeignKeyConstraint(
            ("user_id", "attribute_id", "value_type", "multiple"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id",
             "catalog_attribute_definitions.type", "catalog_attribute_definitions.multiple"),
            name="fk_catalog_cav_definition",
        ),
        sa.ForeignKeyConstraint(
            ("user_id", "attribute_id", "option_id"),
            ("catalog_attribute_options.user_id", "catalog_attribute_options.attribute_id",
             "catalog_attribute_options.id"),
            name="fk_catalog_cav_option",
        ),
        sa.ForeignKeyConstraint(("user_id", "category_id", "attribute_id"),
                                ("catalog_category_attribute_rules.user_id", "catalog_category_attribute_rules.category_id",
                                 "catalog_category_attribute_rules.attribute_id"), name="fk_catalog_cav_rule"),
        sa.UniqueConstraint(
            "user_id", "category_id", "attribute_id", "option_id", "value_text", "value_number",
            "value_boolean", "value_date", name="uq_catalog_cav_value", postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint("position >= 0 AND (multiple OR position = 0)", name="ck_catalog_cav_position"),
        sa.CheckConstraint(
            "num_nonnulls(option_id, value_text, value_number, value_boolean, value_date) = 1 AND ("
            "(value_type = 'enum' AND option_id IS NOT NULL) OR "
            "(value_type = 'color' AND (option_id IS NOT NULL OR value_text ~ '^#[0-9A-F]{6}$')) OR "
            "(value_type = 'string' AND value_text IS NOT NULL AND btrim(value_text) <> '') OR "
            "(value_type = 'number' AND value_number IS NOT NULL AND abs(value_number) < 1e24 "
            "AND scale(value_number) <= 8) OR "
            "(value_type = 'boolean' AND value_boolean IS NOT NULL) OR "
            "(value_type = 'date' AND value_date IS NOT NULL AND isfinite(value_date) "
            "AND value_date BETWEEN DATE '0001-01-01' AND DATE '9999-12-31')) IS TRUE",
            name="ck_catalog_cav_typed_value",
        ),
    )
    op.create_index("ix_catalog_cav_definition", "catalog_category_attribute_values", ["user_id", "attribute_id"])


def downgrade() -> None:
    op.execute("LOCK TABLE catalog_category_attribute_rules, catalog_category_attribute_values IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM catalog_category_attribute_rules) OR EXISTS (SELECT 1 FROM catalog_category_attribute_values) THEN
                RAISE EXCEPTION 'Значения характеристик не пусты: откат схемы остановлен';
            END IF;
        END $$;
    """)
    op.drop_table("catalog_category_attribute_values")
    op.drop_table("catalog_category_attribute_rules")
