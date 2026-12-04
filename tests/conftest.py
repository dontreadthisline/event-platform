"""测试装配：领域单测用固定时钟/内存对象；API 集成测试连本机 PG 测试库。

前提：本机 PostgreSQL 已运行且已创建 eventplatform_test 库（含 PostGIS）。
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from event_platform.api.deps import build_container
from event_platform.config import Settings
from event_platform.infrastructure.db import create_pool

TEST_DSN = "postgresql://localhost:5432/eventplatform_test"
_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
async def api_app() -> AsyncIterator[FastAPI]:
    # 重建 schema（干净且幂等）
    import psycopg

    ddl = (_ROOT / "migrations" / "001_init.sql").read_text(encoding="utf-8")
    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS h3")
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS evt CASCADE")
            cur.execute(ddl.encode("utf-8"))  # 可信静态 DDL 文件，以 bytes 形式执行

    settings = Settings(database_url=TEST_DSN, sweep_interval_s=3600.0, outbox_interval_s=3600.0)
    pool = await create_pool(TEST_DSN)
    container = build_container(settings, pool)
    from event_platform.infrastructure.pg_repositories import PgEventTypeCatalog

    assert isinstance(container.catalog, PgEventTypeCatalog)
    await container.catalog.load()

    app = FastAPI()
    from event_platform.api.errors import register_exception_handlers
    from event_platform.api.routes import events, tiles, verdicts

    app.include_router(events.router)
    app.include_router(verdicts.router)
    app.include_router(tiles.router)
    register_exception_handlers(app)
    app.state.container = container
    yield app
    await pool.close()


@pytest.fixture()
async def clean_db(api_app: FastAPI) -> AsyncIterator[None]:
    """每个用例清空业务表（保留 event_type 种子）。"""
    import psycopg

    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE evt.outbox, evt.event_report, evt.event_verdict, evt.event RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture()
async def client(api_app: FastAPI, clean_db: None) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
