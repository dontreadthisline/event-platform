"""用例：众验提交（CONFIRM 续期 / DENY 裁决，文档 2.3 / 5.3）。"""

from dataclasses import dataclass
from datetime import datetime

from ..domain.event import Event, EventStatus, GeoPoint
from ..domain.exceptions import EventNotFound
from ..domain.ports import Clock, EventRepository, EventTypeCatalog
from ..domain.scoring import distance_weight, haversine_m
from ..domain.verdict import Verdict, VerdictKind


@dataclass(frozen=True, slots=True)
class SubmitVerdictCommand:
    event_id: int
    uid: int
    kind: VerdictKind
    lng: float
    lat: float


@dataclass(frozen=True, slots=True)
class VerdictResult:
    event_id: int
    status: EventStatus
    score: float
    expire_at: datetime
    duplicate: bool


class SubmitVerdictUseCase:
    """众验流程：加载聚合 → 计算距离权重 → 聚合行为裁决 → 事务保存。

    重复投票由数据库唯一约束兜底，用例捕获后返回幂等结果。
    上报者本人对自己的事件不产生计分（文档 2.3）。
    """

    def __init__(self, repo: EventRepository, catalog: EventTypeCatalog, clock: Clock) -> None:
        self._repo = repo
        self._catalog = catalog
        self._clock = clock

    async def execute(self, cmd: SubmitVerdictCommand) -> VerdictResult:
        from ..domain.exceptions import VerdictConflict  # 延迟导入避免循环

        event = await self._repo.get(cmd.event_id)
        if event is None:
            raise EventNotFound(cmd.event_id)

        ttl = await self._catalog.ttl_for(event.type_code)
        assert ttl is not None  # 既有事件的类型必然在字典中

        now = self._clock.now()
        location = GeoPoint(lng=cmd.lng, lat=cmd.lat)

        if cmd.uid == event.reporter_uid:
            weight = 0.0  # 上报者本人：记录但不计分
        else:
            weight = distance_weight(haversine_m(event.location, location))

        event.apply_verdict(cmd.kind, weight, ttl, now)

        verdict = Verdict(
            event_id=cmd.event_id,
            uid=cmd.uid,
            kind=cmd.kind,
            location=location,
            weight=weight,
            created_at=now,
        )
        try:
            await self._repo.save_verdict(verdict, event)
        except VerdictConflict:
            current = await self._repo.get(cmd.event_id)
            assert current is not None
            return VerdictResult(
                event_id=cmd.event_id,
                status=current.status,
                score=current.score,
                expire_at=current.expire_at,
                duplicate=True,
            )

        return VerdictResult(
            event_id=cmd.event_id,
            status=event.status,
            score=event.score,
            expire_at=event.expire_at,
            duplicate=False,
        )


@dataclass(frozen=True, slots=True)
class WithdrawResult:
    status: EventStatus


class WithdrawEventUseCase:
    """上报者撤回（ACTIVE → RESOLVED）。"""

    def __init__(self, repo: EventRepository) -> None:
        self._repo = repo

    async def execute(self, event_id: int, uid: int) -> WithdrawResult:
        event: Event | None = await self._repo.get(event_id)
        if event is None:
            raise EventNotFound(event_id)
        if event.reporter_uid is not None and event.reporter_uid != uid:
            from ..domain.exceptions import DomainError

            raise DomainError(f"uid {uid} is not the reporter of event {event_id}")
        event.withdraw()
        await self._repo.set_status(event_id, event.status)
        return WithdrawResult(status=event.status)
