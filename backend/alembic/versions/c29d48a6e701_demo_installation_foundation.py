"""Isolate synthetic showcase accounts and credentials."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "c29d48a6e701"
down_revision = "b8e1c4d7f260"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("account_kind", sa.String(20), nullable=False, server_default="seller"))
    op.create_check_constraint("ck_users_account_kind", "users", "account_kind IN ('seller', 'showcase_demo')")
    op.create_unique_constraint("uq_users_id_account_kind", "users", ["id", "account_kind"])
    op.add_column("api_tokens", sa.Column("data_origin", sa.String(20), nullable=False, server_default="live"))
    op.alter_column("api_tokens", "encrypted_token", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint("ck_api_tokens_origin_credential", "api_tokens",
        "(data_origin = 'live' AND encrypted_token IS NOT NULL) OR "
        "(data_origin = 'synthetic_demo' AND encrypted_token IS NULL AND NOT is_active "
        "AND is_revoked AND token_type IS NOT NULL AND token_type = 'demo_fixture' "
        "AND external_account_id IS NULL)")
    op.create_unique_constraint("uq_api_tokens_id_owner_origin", "api_tokens", ["id", "user_id", "data_origin"])
    op.create_table("demo_installations",
        sa.Column("id", UUID(), primary_key=True),
        sa.Column("user_id", UUID(), nullable=False),
        sa.Column("token_id", UUID(), nullable=False),
        sa.Column("account_kind", sa.String(20), nullable=False, server_default="showcase_demo"),
        sa.Column("data_origin", sa.String(20), nullable=False, server_default="synthetic_demo"),
        sa.Column("fixture_version", sa.String(40), nullable=False),
        sa.Column("fixture_sha256", sa.String(64), nullable=False),
        sa.Column("period_from", sa.Date(), nullable=False),
        sa.Column("period_to", sa.Date(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, server_default="installing"),
        sa.Column("installed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("account_kind = 'showcase_demo' AND data_origin = 'synthetic_demo'",
                           name="ck_demo_installations_owner_kind"),
        sa.UniqueConstraint("user_id", name="uq_demo_installations_user"),
        sa.UniqueConstraint("token_id", name="uq_demo_installations_token"),
        sa.ForeignKeyConstraint(["user_id","account_kind"], ["users.id","users.account_kind"],
                                name="fk_demo_installations_user_kind", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["token_id","user_id","data_origin"],
                                ["api_tokens.id","api_tokens.user_id","api_tokens.data_origin"],
                                name="fk_demo_installations_token_owner", ondelete="CASCADE"),
        sa.CheckConstraint("state IN ('installing', 'ready', 'failed')", name="ck_demo_installations_state"),
        sa.CheckConstraint("period_from <= period_to", name="ck_demo_installations_period"),
        sa.CheckConstraint("fixture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_demo_installations_sha256"))


def downgrade():
    op.execute("LOCK TABLE users, api_tokens, demo_installations IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM demo_installations)
               OR EXISTS (SELECT 1 FROM users WHERE account_kind <> 'seller')
               OR EXISTS (SELECT 1 FROM api_tokens WHERE data_origin <> 'live') THEN
                RAISE EXCEPTION 'Cannot downgrade with synthetic demo records; preserve the installation first';
            END IF;
        END $$;
    """)
    op.drop_table("demo_installations")
    op.drop_constraint("uq_api_tokens_id_owner_origin", "api_tokens", type_="unique")
    op.drop_constraint("uq_users_id_account_kind", "users", type_="unique")
    op.drop_constraint("ck_api_tokens_origin_credential", "api_tokens", type_="check")
    op.alter_column("api_tokens", "encrypted_token", existing_type=sa.Text(), nullable=False)
    op.drop_column("api_tokens", "data_origin")
    op.drop_constraint("ck_users_account_kind", "users", type_="check")
    op.drop_column("users", "account_kind")
