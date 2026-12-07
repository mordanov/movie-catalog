import asyncio
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL must point to a database to inventory")

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            duplicates = (
                await connection.execute(
                    text(
                        """
                        SELECT
                            CASE
                                WHEN type = 'series' THEN 'tv'
                                WHEN type = 'movie' THEN 'movie'
                                ELSE 'unknown'
                            END AS tmdb_type,
                            external_ids ->> 'tmdb' AS tmdb_id,
                            count(*) AS media_count
                        FROM media
                        WHERE external_ids ? 'tmdb'
                          AND external_ids ->> 'tmdb' ~ '^[0-9]+$'
                        GROUP BY tmdb_type, tmdb_id
                        HAVING count(*) > 1
                        ORDER BY tmdb_type, tmdb_id
                        """
                    )
                )
            ).all()

            print(f"Duplicate TMDB identity groups: {len(duplicates)}")
            for tmdb_type, tmdb_id, media_count in duplicates:
                print(f"{tmdb_type}/{tmdb_id}: {media_count} records")

            ambiguous_count = (
                await connection.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM media
                        WHERE type = 'cartoon'
                          AND external_ids ? 'tmdb'
                          AND external_ids ->> 'tmdb' ~ '^[0-9]+$'
                        """
                    )
                )
            ).scalar_one()
            print(f"Legacy cartoon records with unknown TMDB type: {ambiguous_count}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
