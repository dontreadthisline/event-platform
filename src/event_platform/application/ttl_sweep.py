"""用例：TTL 扫描（ACTIVE → EXPIRED，文档 2.2 / 5.6）。"""

from ..domain.ports import Clock, EventRepository


class SweepExpiredEventsUseCase:
    def __init__(self, repo: EventRepository, clock: Clock) -> None:
        self._repo = repo
        self._clock = clock

    async def execute(self) -> list[int]:
        """返回本次迁移为 EXPIRED 的事件 id 列表。"""
        return await self._repo.expire_due(self._clock.now())
