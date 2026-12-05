from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from core.database import Database


class DemoInstallation(Database.Base):
    __tablename__ = "demo_installations"
    __table_args__ = (
        CheckConstraint("account_kind = 'showcase_demo' AND data_origin = 'synthetic_demo'",
                        name="ck_demo_installations_owner_kind"),
        UniqueConstraint("user_id", name="uq_demo_installations_user"),
        UniqueConstraint("token_id", name="uq_demo_installations_token"),
        ForeignKeyConstraint(["user_id", "account_kind"], ["users.id", "users.account_kind"],
                             name="fk_demo_installations_user_kind", ondelete="CASCADE"),
        ForeignKeyConstraint(["token_id", "user_id", "data_origin"],
                             ["api_tokens.id", "api_tokens.user_id", "api_tokens.data_origin"],
                             name="fk_demo_installations_token_owner", ondelete="CASCADE"),
        CheckConstraint("state IN ('installing', 'ready', 'failed')", name="ck_demo_installations_state"),
        CheckConstraint("period_from <= period_to", name="ck_demo_installations_period"),
        CheckConstraint("fixture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_demo_installations_sha256"),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(), nullable=False)
    token_id: Mapped[UUID] = mapped_column(PG_UUID(), nullable=False)
    account_kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="showcase_demo")
    data_origin: Mapped[str] = mapped_column(String(20), nullable=False, server_default="synthetic_demo")
    fixture_version: Mapped[str] = mapped_column(String(40), nullable=False)
    fixture_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    period_from: Mapped[date] = mapped_column(Date(), nullable=False)
    period_to: Mapped[date] = mapped_column(Date(), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, server_default="installing")
    installed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DemoStockDaily(Database.Base):
    """Дневной остаток из fixture, не текущий снимок склада WB."""

    __tablename__ = "demo_stock_daily"
    __table_args__ = (
        CheckConstraint("stock_end >= 0", name="ck_demo_stock_daily_nonnegative"),
    )

    installation_id: Mapped[UUID] = mapped_column(
        PG_UUID(), ForeignKey("demo_installations.id", ondelete="CASCADE"), primary_key=True
    )
    snapshot_date: Mapped[date] = mapped_column(Date(), primary_key=True)
    nm_id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    stock_end: Mapped[int] = mapped_column(Integer(), nullable=False)
