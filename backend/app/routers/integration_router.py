import hmac
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.models import MediaSource
from app.schemas import SafeAddRequest, SafeAddResponse
from app.services.media_identity import (
    IdempotencyConflictError,
    IdentityConflictError,
    get_idempotent_result,
    get_or_create_tmdb_media,
    resolve_existing_tmdb_media,
    safe_add_request_hash,
)
from app.services.storage import upload_poster
from app.services.tmdb import get_details

router = APIRouter(prefix="/api/integrations/miveralta/v1", tags=["miveralta"])
_SERVICE = "miveralta"


def require_service_token(
    authorization: str | None = Header(default=None),
) -> None:
    expected = get_settings().miveralta_service_token
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Integration service authentication is not configured",
        )
    scheme, _, supplied = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not supplied
        or not hmac.compare_digest(supplied.encode(), expected.encode())
    ):
        raise HTTPException(status_code=401, detail="Invalid service credentials")


def _response(media_id, created: bool) -> SafeAddResponse:
    return SafeAddResponse(
        media_id=media_id,
        created=created,
        canonical_url=f"https://movies.miveralta.ru/media/{media_id}",
    )


@router.get(
    "/media/tmdb/{tmdb_type}/{tmdb_id}",
    response_model=SafeAddResponse,
    dependencies=[Depends(require_service_token)],
)
async def get_tmdb_media(
    tmdb_type: Literal["movie", "tv"],
    tmdb_id: int = Path(gt=0),
    db: AsyncSession = Depends(get_db),
):
    try:
        media = await resolve_existing_tmdb_media(db, tmdb_type, tmdb_id)
    except IdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if media is None:
        raise HTTPException(status_code=404, detail="Media not found")
    return _response(media.id, created=False)


@router.post(
    "/media",
    response_model=SafeAddResponse,
    status_code=201,
    dependencies=[Depends(require_service_token)],
)
async def safe_add_media(
    body: SafeAddRequest,
    idempotency_key: str = Header(
        alias="Idempotency-Key", min_length=1, max_length=255
    ),
    member_id: str | None = Header(
        default=None, alias="X-Miveralta-Member-ID", max_length=255
    ),
    db: AsyncSession = Depends(get_db),
):
    request_hash = safe_add_request_hash(
        body.tmdb_type, body.tmdb_id, body.category, body.cartoon_subtype
    )
    try:
        replay = await get_idempotent_result(
            db, idempotency_key, request_hash, service=_SERVICE
        )
        if replay:
            media, created = replay
            return _response(media.id, created)
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    settings = get_settings()
    if not settings.tmdb_api_key:
        raise HTTPException(status_code=503, detail="TMDB service is not configured")
    try:
        metadata = await get_details(body.tmdb_id, body.tmdb_type, language="ru-RU")
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail="TMDB metadata request failed"
        ) from exc

    if metadata.get("poster_url"):
        filename = f"{body.tmdb_id}_{body.tmdb_type}.jpg"
        try:
            metadata["poster_url"] = await upload_poster(
                metadata["poster_url"], filename
            )
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail="Poster storage request failed"
            ) from exc

    try:
        media, created = await get_or_create_tmdb_media(
            db,
            body.tmdb_type,
            body.tmdb_id,
            metadata,
            body.category,
            body.cartoon_subtype,
            source=MediaSource.web_ui,
            origin="miveralta_assistant",
            actor_id=member_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            service=_SERVICE,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _response(media.id, created)
