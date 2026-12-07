import asyncio
import importlib
import importlib.util
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from unittest.mock import AsyncMock, patch

from app import schemas
from app.auth import get_current_user
from app.config import get_settings
from app.database import get_db
from app.main import app
from app.models import (
    Base,
    IdempotencyRequest,
    Media,
    MediaCategory,
    MediaProviderIdentity,
    MediaSource,
    MediaType,
    WatchedStatus,
)
from app.services import __name__ as service_package

TEST_DB = "postgresql+asyncpg://catalog:changeme@127.0.0.1:5434/moviecatalog_test"
SERVICE_TOKEN = "test-service-token"


@pytest.fixture(scope="module")
async def identity_database():
    engine = create_async_engine(TEST_DB)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield engine, factory
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def identity_sessions(identity_database):
    _, factory = identity_database
    async with factory() as session:
        await session.execute(delete(IdempotencyRequest))
        await session.execute(delete(MediaProviderIdentity))
        await session.execute(delete(Media))
        await session.commit()
    yield factory


@pytest.fixture
async def client(identity_sessions):
    async def override_get_db():
        async with identity_sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: "testuser"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as test_client:
        yield test_client
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def service_credentials(monkeypatch):
    monkeypatch.setenv("MIVERALTA_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("TMDB_API_KEY", "test-tmdb-key")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _identity_service():
    module_name = f"{service_package}.media_identity"
    assert importlib.util.find_spec(module_name) is not None
    return importlib.import_module(module_name)


def _metadata(tmdb_id: int, tmdb_type: str, title: str) -> dict:
    return {
        "tmdb_id": tmdb_id,
        "media_type": tmdb_type,
        "title": title,
        "year": 2024,
        "description": "A test description",
        "poster_url": None,
        "genres": ["Drama"],
        "actors": ["Test Actor"],
        "external_ids": {"tmdb": tmdb_id},
        "rating": 7.5,
    }


def test_safe_add_request_requires_supported_tmdb_identity():
    request_schema = getattr(schemas, "SafeAddRequest", None)
    assert request_schema is not None

    request = request_schema(
        tmdb_id=862,
        tmdb_type="movie",
        category="cartoon",
        cartoon_subtype="pixar",
    )
    assert request.tmdb_id == 862
    assert request.tmdb_type == "movie"

    with pytest.raises(ValueError):
        request_schema(
            tmdb_id=0,
            tmdb_type="movie",
            category="cartoon",
        )
    with pytest.raises(ValueError):
        request_schema(
            tmdb_id=862,
            tmdb_type="person",
            category="cartoon",
        )


@pytest.mark.asyncio
async def test_get_or_create_separates_movie_and_tv_and_replays_idempotency(
    identity_sessions,
):
    service = _identity_service()
    request_hash = "movie-request"

    async with identity_sessions() as session:
        movie, created = await service.get_or_create_tmdb_media(
            session,
            "movie",
            862,
            _metadata(862, "movie", "Movie"),
            MediaCategory.adult_movie,
            idempotency_key="first",
            request_hash=request_hash,
        )
        movie_id = movie.id

    async with identity_sessions() as session:
        replay, replay_created = await service.get_or_create_tmdb_media(
            session,
            "movie",
            862,
            _metadata(862, "movie", "Changed metadata"),
            MediaCategory.adult_movie,
            idempotency_key="first",
            request_hash=request_hash,
        )

    async with identity_sessions() as session:
        tv, tv_created = await service.get_or_create_tmdb_media(
            session,
            "tv",
            862,
            _metadata(862, "tv", "TV"),
            MediaCategory.adult_series,
            idempotency_key="tv",
            request_hash="tv-request",
        )

    assert created is True
    assert replay.id == movie_id
    assert replay_created is True
    assert tv_created is True
    assert tv.id != movie_id


@pytest.mark.asyncio
async def test_get_or_create_reuses_one_matching_legacy_record(identity_sessions):
    service = _identity_service()
    legacy_id = uuid.uuid4()
    async with identity_sessions() as session:
        session.add(
            Media(
                id=legacy_id,
                title="Legacy",
                type=MediaType.movie,
                category=MediaCategory.adult_movie,
                source=MediaSource.web_ui,
                watched_status=WatchedStatus.not_watched,
                external_ids={"tmdb": 862},
                genres=[],
                actors=[],
            )
        )
        await session.commit()

        media, created = await service.get_or_create_tmdb_media(
            session,
            "movie",
            862,
            _metadata(862, "movie", "New metadata"),
            MediaCategory.cartoon,
        )
        mapping = await session.scalar(select(MediaProviderIdentity))

    assert media.id == legacy_id
    assert created is False
    assert mapping.media_id == legacy_id


@pytest.mark.asyncio
async def test_get_or_create_conflicts_when_legacy_cartoon_lost_tmdb_type(
    identity_sessions,
):
    service = _identity_service()
    async with identity_sessions() as session:
        session.add(
            Media(
                title="Legacy cartoon",
                type=MediaType.cartoon,
                category=MediaCategory.cartoon,
                source=MediaSource.web_ui,
                watched_status=WatchedStatus.not_watched,
                external_ids={"tmdb": 862},
                genres=[],
                actors=[],
            )
        )
        await session.commit()

        with pytest.raises(service.IdentityConflictError):
            await service.get_or_create_tmdb_media(
                session,
                "movie",
                862,
                _metadata(862, "movie", "Do not duplicate"),
                MediaCategory.cartoon,
            )

        assert await session.scalar(select(func.count()).select_from(Media)) == 1
        assert (
            await session.scalar(
                select(func.count()).select_from(MediaProviderIdentity)
            )
            == 0
        )


@pytest.mark.asyncio
async def test_get_or_create_conflicts_on_duplicate_legacy_rows_without_inserting(
    identity_sessions,
):
    service = _identity_service()
    async with identity_sessions() as session:
        for title in ("Legacy one", "Legacy two"):
            session.add(
                Media(
                    title=title,
                    type=MediaType.movie,
                    category=MediaCategory.adult_movie,
                    source=MediaSource.web_ui,
                    watched_status=WatchedStatus.not_watched,
                    external_ids={"tmdb": 862},
                    genres=[],
                    actors=[],
                )
            )
        await session.commit()
        before = await session.scalar(select(func.count()).select_from(Media))

        with pytest.raises(service.IdentityConflictError):
            await service.get_or_create_tmdb_media(
                session,
                "movie",
                862,
                _metadata(862, "movie", "Should not be inserted"),
                MediaCategory.adult_movie,
            )

        after = await session.scalar(select(func.count()).select_from(Media))
        mappings = await session.scalar(
            select(func.count()).select_from(MediaProviderIdentity)
        )

    assert after == before == 2
    assert mappings == 0


@pytest.mark.asyncio
async def test_concurrent_get_or_create_returns_one_media(identity_sessions):
    service = _identity_service()

    async def create(key):
        async with identity_sessions() as session:
            return await service.get_or_create_tmdb_media(
                session,
                "movie",
                862,
                _metadata(862, "movie", "Concurrent"),
                MediaCategory.adult_movie,
                idempotency_key=key,
                request_hash=key,
            )

    results = await asyncio.gather(create("parallel-a"), create("parallel-b"))

    assert results[0][0].id == results[1][0].id
    assert sorted(result[1] for result in results) == [False, True]


@pytest.mark.asyncio
async def test_idempotency_key_reuse_with_different_request_conflicts(
    identity_sessions,
):
    service = _identity_service()
    async with identity_sessions() as session:
        await service.get_or_create_tmdb_media(
            session,
            "movie",
            862,
            _metadata(862, "movie", "Movie"),
            MediaCategory.adult_movie,
            idempotency_key="same-key",
            request_hash="first-request",
        )

    async with identity_sessions() as session:
        with pytest.raises(service.IdempotencyConflictError):
            await service.get_or_create_tmdb_media(
                session,
                "movie",
                862,
                _metadata(862, "movie", "Movie"),
                MediaCategory.adult_movie,
                idempotency_key="same-key",
                request_hash="different-request",
            )


@pytest.mark.asyncio
async def test_web_confirm_reuses_existing_tmdb_identity(client, identity_sessions):
    details = _metadata(862, "movie", "Confirmed")
    with (
        patch(
            "app.routers.resolve_router.get_details",
            new_callable=AsyncMock,
            return_value=details,
        ),
        patch(
            "app.routers.resolve_router.upload_poster",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        responses = []
        for _ in range(2):
            responses.append(
                await client.post(
                    "/api/media/confirm",
                    json={
                        "tmdb_id": 862,
                        "media_type": "movie",
                        "category": "adult_movie",
                        "source": "web_ui",
                    },
                )
            )

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    async with identity_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 1


@pytest.mark.asyncio
async def test_manual_create_with_tmdb_identity_uses_shared_guard(
    client, identity_sessions
):
    payload = {
        "title": "Manual TMDB",
        "type": "movie",
        "category": "adult_movie",
        "source": "web_ui",
        "external_ids": {"tmdb": 862},
    }
    responses = [
        await client.post("/api/media", json=payload),
        await client.post("/api/media", json=payload),
    ]

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    async with identity_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("watched_status", ["watched", "watching"])
async def test_manual_tmdb_create_preserves_watched_status(
    client, identity_sessions, watched_status
):
    payload = {
        "title": "Manual TMDB",
        "type": "movie",
        "category": "adult_movie",
        "source": "web_ui",
        "external_ids": {"tmdb": 862},
        "watched_status": watched_status,
    }
    created = await client.post("/api/media", json=payload)
    replay = await client.post(
        "/api/media", json={**payload, "watched_status": "not_watched"}
    )

    assert created.status_code == replay.status_code == 201
    assert created.json()["id"] == replay.json()["id"]
    assert created.json()["watched_status"] == watched_status
    assert replay.json()["watched_status"] == watched_status
    async with identity_sessions() as session:
        media = await session.get(Media, uuid.UUID(created.json()["id"]))
        assert media.watched_status.value == watched_status


@pytest.mark.asyncio
@pytest.mark.parametrize("tmdb_id", [862.7, -0.5, "862.7"])
async def test_manual_tmdb_create_rejects_fractional_ids(
    client, identity_sessions, tmdb_id
):
    response = await client.post(
        "/api/media",
        json={
            "title": "Invalid TMDB",
            "type": "movie",
            "category": "adult_movie",
            "source": "web_ui",
            "external_ids": {"tmdb": tmdb_id},
        },
    )

    assert response.status_code == 422
    async with identity_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tmdb_id", [862, 862.0, "862"])
async def test_manual_tmdb_create_accepts_integral_ids(client, tmdb_id):
    response = await client.post(
        "/api/media",
        json={
            "title": "Valid TMDB",
            "type": "movie",
            "category": "adult_movie",
            "source": "web_ui",
            "external_ids": {"tmdb": tmdb_id},
        },
    )

    assert response.status_code == 201
    assert response.json()["external_ids"]["tmdb"] == 862


@pytest.mark.asyncio
async def test_manual_cartoon_with_tmdb_id_requires_tmdb_type(client):
    payload = {
        "title": "TMDB cartoon",
        "type": "cartoon",
        "category": "cartoon",
        "source": "web_ui",
        "external_ids": {"tmdb": 862},
    }

    missing_type = await client.post("/api/media", json=payload)
    explicit_type = await client.post(
        "/api/media",
        json={**payload, "tmdb_type": "tv"},
    )

    assert missing_type.status_code == 422
    assert explicit_type.status_code == 201


@pytest.mark.asyncio
async def test_safe_add_get_rejects_missing_and_invalid_service_credentials(
    client, service_credentials
):
    without_token = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/movie/862"
    )
    with_invalid_token = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/movie/862",
        headers={"Authorization": "Bearer wrong-token"},
    )

    assert without_token.status_code == 401
    assert with_invalid_token.status_code == 401


@pytest.mark.asyncio
async def test_safe_add_get_validates_tmdb_type_and_returns_not_found(
    client, service_credentials
):
    headers = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    invalid_type = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/person/862",
        headers=headers,
    )
    missing = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/movie/862",
        headers=headers,
    )

    assert invalid_type.status_code == 422
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_safe_add_get_reuses_single_legacy_record_and_conflicts_on_duplicates(
    client, identity_sessions, service_credentials
):
    headers = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    async with identity_sessions() as session:
        session.add(
            Media(
                title="Legacy",
                type=MediaType.movie,
                category=MediaCategory.cartoon,
                source=MediaSource.web_ui,
                watched_status=WatchedStatus.not_watched,
                external_ids={"tmdb": 862},
                genres=[],
                actors=[],
            )
        )
        await session.commit()
        legacy_id = str(await session.scalar(select(Media.id)))

    reused = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/movie/862",
        headers=headers,
    )
    assert reused.status_code == 200
    assert reused.json()["media_id"] == legacy_id
    assert reused.json()["created"] is False

    async with identity_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 1


@pytest.mark.asyncio
async def test_safe_add_get_conflicts_on_duplicate_legacy_records(
    client, identity_sessions, service_credentials
):
    async with identity_sessions() as session:
        for title in ("Legacy one", "Legacy two"):
            session.add(
                Media(
                    title=title,
                    type=MediaType.movie,
                    category=MediaCategory.adult_movie,
                    source=MediaSource.web_ui,
                    watched_status=WatchedStatus.not_watched,
                    external_ids={"tmdb": 862},
                    genres=[],
                    actors=[],
                )
            )
        await session.commit()

    conflict = await client.get(
        "/api/integrations/miveralta/v1/media/tmdb/movie/862",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )

    assert conflict.status_code == 409
    async with identity_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 2


@pytest.mark.asyncio
async def test_safe_add_post_requires_idempotency_key(client, service_credentials):
    response = await client.post(
        "/api/integrations/miveralta/v1/media",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
        json={
            "tmdb_id": 862,
            "tmdb_type": "movie",
            "category": "adult_movie",
        },
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_safe_add_fails_closed_when_service_secret_is_unconfigured(
    client, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "app.routers.integration_router.get_settings",
        lambda: SimpleNamespace(miveralta_service_token="", tmdb_api_key=""),
    )
    response = await client.get("/api/integrations/miveralta/v1/media/tmdb/movie/862")

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_safe_add_fails_when_tmdb_is_unconfigured(
    client, service_credentials, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "app.routers.integration_router.get_settings",
        lambda: SimpleNamespace(
            miveralta_service_token=SERVICE_TOKEN,
            tmdb_api_key="",
        ),
    )
    response = await client.post(
        "/api/integrations/miveralta/v1/media",
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "Idempotency-Key": "missing-tmdb-key",
        },
        json={
            "tmdb_id": 862,
            "tmdb_type": "movie",
            "category": "adult_movie",
        },
    )

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_safe_add_post_is_idempotent_and_returns_canonical_url(
    client, identity_sessions, service_credentials
):
    details = _metadata(862, "movie", "Safe Add")
    headers = {
        "Authorization": f"Bearer {SERVICE_TOKEN}",
        "Idempotency-Key": "safe-add-862",
        "X-Miveralta-Member-ID": "member-7",
    }
    with (
        patch(
            "app.routers.integration_router.get_details",
            new_callable=AsyncMock,
            side_effect=[details, RuntimeError("TMDB unavailable on retry")],
        ),
        patch(
            "app.routers.integration_router.upload_poster",
            new_callable=AsyncMock,
            return_value="https://media.example/poster.jpg",
        ),
    ):
        first = await client.post(
            "/api/integrations/miveralta/v1/media",
            headers=headers,
            json={
                "tmdb_id": 862,
                "tmdb_type": "movie",
                "category": "adult_movie",
                "title": "Untrusted client title",
            },
        )
        retry = await client.post(
            "/api/integrations/miveralta/v1/media",
            headers=headers,
            json={
                "tmdb_id": 862,
                "tmdb_type": "movie",
                "category": "adult_movie",
                "title": "Untrusted client title",
            },
        )

    assert first.status_code == retry.status_code == 201
    assert first.json()["media_id"] == retry.json()["media_id"]
    assert first.json()["created"] is True
    assert retry.json()["created"] is True
    assert first.json()["canonical_url"] == (
        f"https://movies.miveralta.ru/media/{first.json()['media_id']}"
    )
    async with identity_sessions() as session:
        media = await session.get(Media, uuid.UUID(first.json()["media_id"]))
        assert media.title == "Safe Add"
        assert media.watched_status == WatchedStatus.not_watched
        assert media.origin == "miveralta_assistant"
        assert media.initiating_member_id == "member-7"


@pytest.mark.asyncio
async def test_safe_add_post_rejects_idempotency_key_reuse_with_new_payload(
    client, service_credentials
):
    headers = {
        "Authorization": f"Bearer {SERVICE_TOKEN}",
        "Idempotency-Key": "same-request-key",
    }
    with patch(
        "app.routers.integration_router.get_details",
        new_callable=AsyncMock,
        return_value=_metadata(862, "movie", "Safe Add"),
    ):
        first = await client.post(
            "/api/integrations/miveralta/v1/media",
            headers=headers,
            json={
                "tmdb_id": 862,
                "tmdb_type": "movie",
                "category": "adult_movie",
            },
        )
        conflict = await client.post(
            "/api/integrations/miveralta/v1/media",
            headers=headers,
            json={
                "tmdb_id": 862,
                "tmdb_type": "movie",
                "category": "family_movie",
            },
        )

    assert first.status_code == 201
    assert conflict.status_code == 409


@pytest.mark.asyncio
async def test_safe_add_post_reports_provider_failure(client, service_credentials):
    with patch(
        "app.routers.integration_router.get_details",
        new_callable=AsyncMock,
        side_effect=RuntimeError("TMDB unavailable"),
    ):
        response = await client.post(
            "/api/integrations/miveralta/v1/media",
            headers={
                "Authorization": f"Bearer {SERVICE_TOKEN}",
                "Idempotency-Key": "provider-failure",
            },
            json={
                "tmdb_id": 862,
                "tmdb_type": "movie",
                "category": "adult_movie",
            },
        )

    assert response.status_code == 502
    assert "TMDB unavailable" not in response.text
