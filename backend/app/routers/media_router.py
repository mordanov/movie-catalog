import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models import Media, MediaCategory, MediaType, WatchedStatus
from app.schemas import (
    MediaCreate,
    MediaListResponse,
    MediaResponse,
    MediaUpdate,
    StatsResponse,
)
from app.services.media_identity import IdentityConflictError, get_or_create_tmdb_media


class GenresResponse(BaseModel):
    genres: list[str]


router = APIRouter(prefix="/api/media", tags=["media"])
stats_router = APIRouter(prefix="/api", tags=["stats"])


@router.get("", response_model=MediaListResponse)
async def list_media(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    category: MediaCategory | None = None,
    type: MediaType | None = None,
    watched_status: WatchedStatus | None = None,
    search: str | None = None,
    genre: str | None = None,
    sort_by: str = Query("added_at", pattern="^(added_at|rating|year|title)$"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    q = select(Media)
    if category:
        q = q.where(Media.category == category)
    if type:
        q = q.where(Media.type == type)
    if watched_status:
        q = q.where(Media.watched_status == watched_status)
    if search:
        pattern = f"%{search}%"
        q = q.where(Media.title.ilike(pattern) | Media.title_ru.ilike(pattern))
    if genre:
        q = q.where(Media.genres.contains([genre]))

    total_q = select(func.count()).select_from(q.subquery())
    total = (await db.execute(total_q)).scalar_one()

    order_col = {
        "added_at": Media.added_at.desc(),
        "rating": Media.rating_external.desc().nulls_last(),
        "year": Media.year.desc().nulls_last(),
        "title": Media.title.asc(),
    }[sort_by]
    q = q.order_by(order_col).offset((page - 1) * page_size).limit(page_size)
    items = (await db.execute(q)).scalars().all()
    return MediaListResponse(items=items, total=total, page=page, page_size=page_size)


# /random MUST be before /{media_id} so FastAPI doesn't treat "random" as a UUID
@router.get("/random", response_model=MediaResponse)
async def random_media(
    category: MediaCategory | None = None,
    type: MediaType | None = None,
    watched_status: WatchedStatus | None = None,
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    q = select(Media)
    if category:
        q = q.where(Media.category == category)
    if type:
        q = q.where(Media.type == type)
    if watched_status:
        q = q.where(Media.watched_status == watched_status)
    q = q.order_by(func.random()).limit(1)
    result = (await db.execute(q)).scalar_one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail="No media found")
    return result


@stats_router.get("/genres", response_model=GenresResponse)
async def list_genres(
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    result = await db.execute(
        text("SELECT DISTINCT unnest(genres) AS g FROM media ORDER BY g")
    )
    return GenresResponse(genres=[row[0] for row in result.all()])


@stats_router.get("/stats", response_model=StatsResponse)
async def stats(
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    total = (await db.execute(select(func.count(Media.id)))).scalar_one()

    by_type: dict[str, int] = {}
    for row in (
        await db.execute(select(Media.type, func.count()).group_by(Media.type))
    ).all():
        by_type[row[0].value] = row[1]

    by_category: dict[str, int] = {}
    for row in (
        await db.execute(select(Media.category, func.count()).group_by(Media.category))
    ).all():
        by_category[row[0].value] = row[1]

    by_watched: dict[str, int] = {}
    for row in (
        await db.execute(
            select(Media.watched_status, func.count()).group_by(Media.watched_status)
        )
    ).all():
        by_watched[row[0].value] = row[1]

    return StatsResponse(
        total=total,
        by_type=by_type,
        by_category=by_category,
        by_watched_status=by_watched,
    )


@router.post("", response_model=MediaResponse, status_code=status.HTTP_201_CREATED)
async def create_media(
    body: MediaCreate,
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    tmdb_id = body.external_ids.get("tmdb")
    if tmdb_id is not None:
        if isinstance(tmdb_id, float) and not tmdb_id.is_integer():
            raise HTTPException(status_code=422, detail="Invalid TMDB ID")
        try:
            tmdb_id = int(tmdb_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid TMDB ID") from exc
        if tmdb_id <= 0:
            raise HTTPException(status_code=422, detail="Invalid TMDB ID")

        if body.type == MediaType.series:
            tmdb_type = "tv"
        elif body.type == MediaType.movie:
            tmdb_type = "movie"
        elif body.tmdb_type is None:
            raise HTTPException(
                status_code=422,
                detail="TMDB type is required for cartoon records",
            )
        else:
            tmdb_type = body.tmdb_type
        if body.tmdb_type and body.tmdb_type != tmdb_type:
            raise HTTPException(status_code=422, detail="TMDB type conflicts with type")

        metadata = body.model_dump(exclude={"tmdb_type"})
        metadata["catalog_type"] = body.type
        metadata["rating"] = metadata.pop("rating_external")
        try:
            media, _ = await get_or_create_tmdb_media(
                db,
                tmdb_type,
                tmdb_id,
                metadata,
                body.category,
                body.cartoon_subtype,
                source=body.source,
                watched_status=body.watched_status,
                added_by=body.added_by,
                notes=body.notes,
            )
        except IdentityConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return media

    media = Media(**body.model_dump(exclude={"tmdb_type"}))
    db.add(media)
    await db.commit()
    await db.refresh(media)
    return media


@router.get("/{media_id}", response_model=MediaResponse)
async def get_media(
    media_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    media = await db.get(Media, media_id)
    if not media:
        raise HTTPException(status_code=404, detail="Not found")
    return media


@router.patch("/{media_id}", response_model=MediaResponse)
async def patch_media(
    media_id: uuid.UUID,
    body: MediaUpdate,
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    media = await db.get(Media, media_id)
    if not media:
        raise HTTPException(status_code=404, detail="Not found")
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(media, field, value)
    await db.commit()
    await db.refresh(media)
    return media


@router.delete("/{media_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_media(
    media_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(get_current_user),
):
    media = await db.get(Media, media_id)
    if not media:
        raise HTTPException(status_code=404, detail="Not found")
    await db.delete(media)
    await db.commit()
