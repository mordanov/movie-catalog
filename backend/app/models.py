import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class MediaType(str, enum.Enum):
    movie = "movie"
    cartoon = "cartoon"
    series = "series"


class MediaCategory(str, enum.Enum):
    kids_series = "kids_series"
    adult_series = "adult_series"
    family_movie = "family_movie"
    adult_movie = "adult_movie"
    cartoon = "cartoon"


class CartoonSubtype(str, enum.Enum):
    disney = "disney"
    pixar = "pixar"
    soviet = "soviet"
    russian = "russian"
    other = "other"


class WatchedStatus(str, enum.Enum):
    not_watched = "not_watched"
    watching = "watching"
    watched = "watched"


class MediaSource(str, enum.Enum):
    telegram_text = "telegram_text"
    telegram_screenshot = "telegram_screenshot"
    web_ui = "web_ui"


class Media(Base):
    __tablename__ = "media"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    title_ru: Mapped[str | None] = mapped_column(String(500), nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    poster_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    type: Mapped[MediaType] = mapped_column(
        Enum(MediaType, name="media_type"), nullable=False
    )
    category: Mapped[MediaCategory] = mapped_column(
        Enum(MediaCategory, name="media_category"), nullable=False
    )
    cartoon_subtype: Mapped[CartoonSubtype | None] = mapped_column(
        Enum(CartoonSubtype, name="cartoon_subtype"), nullable=True
    )
    genres: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default="{}"
    )
    actors: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default="{}"
    )
    external_ids: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    rating_external: Mapped[float | None] = mapped_column(Float, nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    watched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    watched_status: Mapped[WatchedStatus] = mapped_column(
        Enum(WatchedStatus, name="watched_status"),
        nullable=False,
        default=WatchedStatus.not_watched,
        server_default=text("'not_watched'"),
    )
    source: Mapped[MediaSource] = mapped_column(
        Enum(MediaSource, name="media_source"), nullable=False
    )
    added_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    trailer_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    origin: Mapped[str | None] = mapped_column(String(64), nullable=True)
    initiating_member_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )


class MediaProviderIdentity(Base):
    __tablename__ = "media_provider_identities"
    __table_args__ = (
        UniqueConstraint(
            "provider", "media_type", "external_id", name="uq_media_provider_identity"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    media_type: Mapped[str] = mapped_column(String(8), nullable=False)
    external_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("media.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IdempotencyRequest(Base):
    __tablename__ = "idempotency_requests"
    __table_args__ = (
        UniqueConstraint(
            "service", "idempotency_key", name="uq_idempotency_service_key"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    media_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("media.id", ondelete="CASCADE"), nullable=False
    )
    created: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BotUser(Base):
    __tablename__ = "bot_users"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    added_by_telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
