"""基础设施：数据库连接池与时钟。"""

from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from psycopg.rows import dict_row

Row = dict[str, Any]
Pool = AsyncConnectionPool[AsyncConnection[Row]]


async def create_pool(dsn: str, max_size: int = 10) -> Pool:
    pool: Pool = AsyncConnectionPool(
        dsn,
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=max_size,
        open=False,
    )
    await pool.open()
    return pool


class SystemClock:
    """生产时钟（UTC aware）。"""

    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """测试时钟：返回固定时间。"""

    def __init__(self, fixed: datetime) -> None:
        self._fixed = fixed

    def now(self) -> datetime:
        return self._fixed
