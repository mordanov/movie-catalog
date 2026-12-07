import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CartoonSubtype,
    IdempotencyRequest,
    Media,
    MediaCategory,
    MediaProviderIdentity,
    MediaSource,
    MediaType,
    WatchedStatus,
)


class IdentityConflictError(Exception):
    pass


class IdempotencyConflictError(Exception):
    pass


def safe_add_request_hash(
    tmdb_type: str,
    tmdb_id: int,
    category: MediaCategory,
    cartoon_subtype: CartoonSubtype | None,
) -> str:
    payload = {
        "tmdb_type": tmdb_type,
        "tmdb_id": tmdb_id,
        "category": category.value,
        "cartoon_subtype": cartoon_subtype.value if cartoon_subtype else None,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def _lock(db: AsyncSession, *keys: str) -> None:
    for key in sorted(keys):
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0)))
        )


def _identity_query(tmdb_type: str, tmdb_id: int):
    return select(MediaProviderIdentity).where(
        MediaProviderIdentity.provider == "tmdb",
        MediaProviderIdentity.media_type == tmdb_type,
        MediaProviderIdentity.external_id == tmdb_id,
    )


def _legacy_query(tmdb_type: str, tmdb_id: int):
    query = select(Media).where(Media.external_ids["tmdb"].astext == str(tmdb_id))
    if tmdb_type == "tv":
        return query.where(Media.type == MediaType.series)
    return query.where(Media.type == MediaType.movie)


async def _legacy_matches(
    db: AsyncSession, tmdb_type: str, tmdb_id: int
) -> list[Media]:
    matches = (await db.execute(_legacy_query(tmdb_type, tmdb_id))).scalars().all()
    unknown_type = await db.scalar(
        select(func.count())
        .select_from(Media)
        .where(
            Media.external_ids["tmdb"].astext == str(tmdb_id),
            Media.type == MediaType.cartoon,
        )
    )
    if unknown_type:
        raise IdentityConflictError(
            "Legacy cartoon records do not preserve the TMDB media type"
        )
    if len(matches) > 1:
        raise IdentityConflictError("Multiple legacy media records match TMDB identity")
    return matches


def _media_type(tmdb_type: str, category: MediaCategory, metadata: dict) -> MediaType:
    if "catalog_type" in metadata:
        catalog_type = metadata["catalog_type"]
        if isinstance(catalog_type, MediaType):
            return catalog_type
        return MediaType(catalog_type)
    if category == MediaCategory.cartoon:
        return MediaType.cartoon
    return MediaType.series if tmdb_type == "tv" else MediaType.movie


async def resolve_existing_tmdb_media(
    db: AsyncSession, tmdb_type: str, tmdb_id: int
) -> Media | None:
    if tmdb_type not in {"movie", "tv"} or tmdb_id <= 0:
        raise ValueError("Invalid TMDB identity")

    identity_key = f"tmdb:{tmdb_type}:{tmdb_id}"
    await _lock(db, identity_key)
    identity = await db.scalar(_identity_query(tmdb_type, tmdb_id))
    if identity:
        media = await db.get(Media, identity.media_id)
        if media is not None:
            await db.commit()
        return media

    matches = await _legacy_matches(db, tmdb_type, tmdb_id)
    if not matches:
        await db.commit()
        return None

    media = matches[0]
    db.add(
        MediaProviderIdentity(
            provider="tmdb",
            media_type=tmdb_type,
            external_id=tmdb_id,
            media_id=media.id,
        )
    )
    await db.commit()
    return media


async def get_idempotent_result(
    db: AsyncSession,
    idempotency_key: str,
    request_hash: str,
    service: str = "miveralta",
) -> tuple[Media, bool] | None:
    await _lock(db, f"idempotency:{service}:{idempotency_key}")
    previous = await db.scalar(
        select(IdempotencyRequest).where(
            IdempotencyRequest.service == service,
            IdempotencyRequest.idempotency_key == idempotency_key,
        )
    )
    if not previous:
        await db.commit()
        return None
    if previous.request_hash != request_hash:
        raise IdempotencyConflictError(
            "Idempotency key was already used for a different request"
        )
    media = await db.get(Media, previous.media_id)
    if media is None:
        raise IdentityConflictError("Idempotent media result no longer exists")
    await db.commit()
    return media, previous.created


async def get_or_create_tmdb_media(
    db: AsyncSession,
    tmdb_type: str,
    tmdb_id: int,
    metadata: dict,
    category: MediaCategory,
    cartoon_subtype: CartoonSubtype | None = None,
    *,
    source: MediaSource = MediaSource.web_ui,
    watched_status: WatchedStatus = WatchedStatus.not_watched,
    added_by: str | None = None,
    notes: str | None = None,
    origin: str | None = None,
    actor_id: str | None = None,
    idempotency_key: str | None = None,
    request_hash: str | None = None,
    service: str = "miveralta",
) -> tuple[Media, bool]:
    if tmdb_type not in {"movie", "tv"} or tmdb_id <= 0:
        raise ValueError("Invalid TMDB identity")

    identity_key = f"tmdb:{tmdb_type}:{tmdb_id}"
    lock_keys = [identity_key]
    if idempotency_key:
        lock_keys.append(f"idempotency:{service}:{idempotency_key}")
    await _lock(db, *lock_keys)

    if idempotency_key:
        if request_hash is None:
            request_hash = safe_add_request_hash(
                tmdb_type, tmdb_id, category, cartoon_subtype
            )
        previous = await db.scalar(
            select(IdempotencyRequest).where(
                IdempotencyRequest.service == service,
                IdempotencyRequest.idempotency_key == idempotency_key,
            )
        )
        if previous:
            if previous.request_hash != request_hash:
                raise IdempotencyConflictError(
                    "Idempotency key was already used for a different request"
                )
            media = await db.get(Media, previous.media_id)
            if media is None:
                raise IdentityConflictError("Idempotent media result no longer exists")
            await db.commit()
            return media, previous.created

    identity = await db.scalar(_identity_query(tmdb_type, tmdb_id))
    created = False
    if identity:
        media = await db.get(Media, identity.media_id)
        if media is None:
            raise IdentityConflictError("TMDB identity points to missing media")
    else:
        matches = await _legacy_matches(db, tmdb_type, tmdb_id)
        if matches:
            media = matches[0]
            db.add(
                MediaProviderIdentity(
                    provider="tmdb",
                    media_type=tmdb_type,
                    external_id=tmdb_id,
                    media_id=media.id,
                )
            )
        else:
            if not metadata.get("title"):
                raise ValueError("TMDB metadata must include a title")
            external_ids = dict(metadata.get("external_ids") or {})
            external_ids["tmdb"] = tmdb_id
            media = Media(
                id=uuid.uuid4(),
                title=metadata["title"],
                title_ru=metadata.get("title_ru"),
                year=metadata.get("year"),
                description=metadata.get("description"),
                poster_url=metadata.get("poster_url"),
                type=_media_type(tmdb_type, category, metadata),
                category=category,
                cartoon_subtype=cartoon_subtype,
                genres=metadata.get("genres") or [],
                actors=metadata.get("actors") or [],
                external_ids=external_ids,
                rating_external=metadata.get("rating"),
                watched_status=watched_status,
                source=source,
                added_by=added_by,
                notes=notes,
                trailer_url=metadata.get("trailer_url"),
                origin=origin,
                initiating_member_id=actor_id,
            )
            db.add(media)
            await db.flush()
            db.add(
                MediaProviderIdentity(
                    provider="tmdb",
                    media_type=tmdb_type,
                    external_id=tmdb_id,
                    media_id=media.id,
                )
            )
            created = True

    if idempotency_key:
        db.add(
            IdempotencyRequest(
                service=service,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                media_id=media.id,
                created=created,
            )
        )
    await db.commit()
    await db.refresh(media)
    return media, created
