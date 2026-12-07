import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base, Media


DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://catalog:changeme@127.0.0.1:5434/moviecatalog_test",
)


def _migration():
    path = Path(__file__).parents[1] / "alembic/versions/003_tmdb_safe_add.py"
    spec = importlib.util.spec_from_file_location("tmdb_safe_add_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


async def _run_migration_in_isolated_schema(callback, before_migrate=None):
    database_url = make_url(DATABASE_URL)
    if (
        database_url.host not in {"127.0.0.1", "localhost"}
        or database_url.port != 5434
        or database_url.database != "moviecatalog_test"
    ):
        raise RuntimeError(
            "Migration tests require local moviecatalog_test on port 5434"
        )
    schema = f"safe_add_{uuid.uuid4().hex}"
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await connection.execute(
                text("CREATE TABLE media (id UUID PRIMARY KEY, external_ids JSONB)")
            )
            if before_migrate:
                await before_migrate(connection)
            result = await connection.run_sync(
                lambda sync_connection: _apply_migration(sync_connection)
            )
            await callback(connection, result)
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await engine.dispose()


def _apply_migration(connection):
    migration = _migration()
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        migration.upgrade()
    inspector = inspect(connection)
    return {
        "identity_constraints": inspector.get_unique_constraints(
            "media_provider_identities"
        ),
        "idempotency_constraints": inspector.get_unique_constraints(
            "idempotency_requests"
        ),
    }


def test_safe_add_models_define_unique_tmdb_and_idempotency_keys():
    identities = Base.metadata.tables.get("media_provider_identities")
    requests = Base.metadata.tables.get("idempotency_requests")

    assert identities is not None
    assert requests is not None
    assert any(
        {column.name for column in constraint.columns}
        == {"provider", "media_type", "external_id"}
        for constraint in identities.constraints
    )
    assert any(
        {column.name for column in constraint.columns}
        == {"service", "idempotency_key"}
        for constraint in requests.constraints
    )
    assert hasattr(Media, "origin")
    assert hasattr(Media, "initiating_member_id")


@pytest.mark.asyncio
async def test_migration_creates_unique_constraints_without_changing_legacy_media():
    media_id = uuid.uuid4()

    async def verify_migration(connection, migration_result):
        assert {
            constraint["name"]
            for constraint in migration_result["identity_constraints"]
        } == {"uq_media_provider_identity"}
        assert {
            constraint["name"]
            for constraint in migration_result["idempotency_constraints"]
        } == {"uq_idempotency_service_key"}
        assert {
            row[0]
            for row in (
                await connection.execute(text("SELECT id FROM media"))
            ).all()
        } == {media_id}

    async def seed(connection):
        await connection.execute(
            text(
                "INSERT INTO media (id, external_ids) "
                "VALUES (:id, '{\"tmdb\": 862}')"
            ),
            {"id": media_id},
        )

    await _run_migration_in_isolated_schema(verify_migration, seed)
