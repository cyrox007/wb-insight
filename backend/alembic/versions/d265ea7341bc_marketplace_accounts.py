"""Независимая идентичность кабинета маркетплейса без переноса старых фактов."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "d265ea7341bc"
down_revision = "a6f9c2d8e041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    marketplace = postgresql.ENUM(name="marketplace_enum", create_type=False)
    op.create_table(
        "marketplace_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("marketplace", marketplace, nullable=False),
        sa.Column("external_account_id", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("id", "user_id", "marketplace", name="uq_marketplace_accounts_scope"),
        sa.UniqueConstraint(
            "user_id", "marketplace", "external_account_id",
            name="uq_marketplace_accounts_owner_provider_external",
        ),
        sa.CheckConstraint(
            "external_account_id = btrim(external_account_id) AND external_account_id <> ''",
            name="ck_marketplace_accounts_external_id",
        ),
    )
    op.add_column("api_tokens", sa.Column("marketplace_account_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_api_tokens_marketplace_account_scope", "api_tokens", "marketplace_accounts",
        ["marketplace_account_id", "user_id", "marketplace"], ["id", "user_id", "marketplace"],
    )
    op.create_check_constraint(
        "ck_api_tokens_linked_live", "api_tokens",
        "marketplace_account_id IS NULL OR data_origin = 'live'",
    )
    op.create_index("ix_api_tokens_marketplace_account_id", "api_tokens", ["marketplace_account_id"])


def downgrade() -> None:
    # Не допускаем молчаливой потери постоянных UUID после появления кабинетов.
    op.execute("LOCK TABLE api_tokens, marketplace_accounts IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN
           IF EXISTS (SELECT 1 FROM marketplace_accounts) THEN
               RAISE EXCEPTION 'Есть сохранённые кабинеты: отключите потребителя, не удаляя связи';
           END IF;
           END $$"""
    )
    op.drop_index("ix_api_tokens_marketplace_account_id", table_name="api_tokens")
    op.drop_constraint("ck_api_tokens_linked_live", "api_tokens", type_="check")
    op.drop_constraint("fk_api_tokens_marketplace_account_scope", "api_tokens", type_="foreignkey")
    op.drop_column("api_tokens", "marketplace_account_id")
    op.drop_table("marketplace_accounts")
