"""进程内后台任务：TTL 扫描与 outbox 消费的调度运行时。

职责边界：本模块是可替换的基础设施组件——
TTL 扫描在原型中由进程内循环承担，生产环境替换为 pg_cron；
outbox 消费在原型中以日志输出模拟广播与挖掘回流，生产替换为 PGMQ Worker。
调度参数与依赖（扫描用例、drain 函数）由组合根注入，与 FastAPI 装配解耦。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from ..application.ttl_sweep import SweepExpiredEventsUseCase

logger = logging.getLogger(__name__)

DrainFn = Callable[[], Awaitable[object]]


class BackgroundTasks:
    """管理进程内后台任务的启动与优雅停止。

    sweep_expired：TTL 扫描用例（pg_cron 的应用内替身）。
    drain：outbox 消费函数（PGMQ Worker 的应用内替身）。
    """

    def __init__(
        self,
        sweep_expired: SweepExpiredEventsUseCase,
        drain: DrainFn,
        sweep_interval_s: float,
        outbox_interval_s: float,
    ) -> None:
        self._sweep_expired = sweep_expired
        self._drain = drain
        self._sweep_interval_s = sweep_interval_s
        self._outbox_interval_s = outbox_interval_s
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._sweep_loop(), name="ttl-sweep"),
            asyncio.create_task(self._outbox_loop(), name="outbox-drain"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _sweep_loop(self) -> None:
        while True:
            try:
                expired = await self._sweep_expired.execute()
                if expired:
                    logger.info("TTL sweep: %d events expired: %s", len(expired), expired)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ttl sweep failed")
            await asyncio.sleep(self._sweep_interval_s)

    async def _outbox_loop(self) -> None:
        while True:
            try:
                await self._drain()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("outbox drain failed")
            await asyncio.sleep(self._outbox_interval_s)
