"""接口层：FastAPI 应用入口（纯组合根——装配与注册，不含业务逻辑）。"""

# pyright: reportDeprecated=false
# （asynccontextmanager 在 Python 3.14 标记 deprecated（PEP 834），
#  但 FastAPI/Starlette 的 lifespan 类型签名尚未接受裸 async generator，
#  装饰器写法仍是兼容标准，特此关闭该报告）

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ..config import Settings
from ..infrastructure.background import BackgroundTasks
from ..infrastructure.db import create_pool
from ..infrastructure.pg_repositories import PgEventTypeCatalog, drain_outbox
from .deps import build_container
from .errors import register_exception_handlers
from .routes import events, tiles, verdicts

logger = logging.getLogger("event_platform")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    pool = await create_pool(settings.database_url, max_size=settings.db_pool_max)
    container = build_container(settings, pool)
    assert isinstance(container.catalog, PgEventTypeCatalog)
    await container.catalog.load()
    app.state.container = container

    background = BackgroundTasks(
        sweep_expired=container.sweep_expired,
        drain=lambda: drain_outbox(pool),
        sweep_interval_s=settings.sweep_interval_s,
        outbox_interval_s=settings.outbox_interval_s,
    )
    background.start()
    logger.info("event platform started (db=%s)", settings.database_url)
    try:
        yield
    finally:
        await background.stop()
        await pool.close()
        logger.info("event platform stopped")


app = FastAPI(
    title="Traffic Event Platform",
    version="1.0.0",
    description="交通事件上报与众验系统",
    lifespan=lifespan,
)
app.include_router(events.router)
app.include_router(verdicts.router)
app.include_router(tiles.router)
register_exception_handlers(app)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
