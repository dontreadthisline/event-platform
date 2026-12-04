"""用例：事件上报（判重合并，文档 2.4 / 5.2）。"""

from dataclasses import dataclass
from datetime import datetime

from ..domain.event import Event, EventSource, EventStatus, GeoPoint
from ..domain.exceptions import UnknownEventType
from ..domain.ports import Clock, EventRepository, EventTypeCatalog, H3Provider
from ..domain.verdict import MergePolicy


@dataclass(frozen=True, slots=True)
class ReportEventCommand:
    type_code: str
    lng: float
    lat: float
    source: EventSource = EventSource.USER
    occurred_at: datetime | None = None
    uid: int | None = None
    road_segment_id: str | None = None
    direction: int | None = None
    metadata: dict[str, object] | None = None
    evidence: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ReportEventResult:
    event_id: int
    merged: bool
    status: EventStatus
    score: float
    expire_at: datetime


class ReportEventUseCase:
    """上报流程：判重查询 → 命中并入 / 未命中新建（同一事务内写 outbox 与审计）。"""

    def __init__(
        self,
        repo: EventRepository,
        catalog: EventTypeCatalog,
        h3: H3Provider,
        clock: Clock,
        policy: MergePolicy = MergePolicy(),
    ) -> None:
        self._repo = repo
        self._catalog = catalog
        self._h3 = h3
        self._clock = clock
        self._policy = policy

    async def execute(self, cmd: ReportEventCommand) -> ReportEventResult:
        ttl = await self._catalog.ttl_for(cmd.type_code)
        if ttl is None:
            raise UnknownEventType(cmd.type_code)

        now = self._clock.now()
        occurred_at = cmd.occurred_at or now

        cell9 = self._h3.cell(cmd.lng, cmd.lat, self._policy.resolution)
        cells = self._h3.disk(cell9, self._policy.k_ring)

        report_payload: dict[str, object] = {
            "type_code": cmd.type_code,
            "lng": cmd.lng,
            "lat": cmd.lat,
            "source": cmd.source.value,
            "occurred_at": occurred_at.isoformat(),
            "uid": cmd.uid,
        }

        candidate = await self._repo.find_merge_candidate(
            cells, cmd.type_code, occurred_at, self._policy.window
        )
        if candidate is not None:
            candidate.merge_report(cmd.source, ttl, now)
            await self._repo.save_merge(candidate, report_payload)
            return ReportEventResult(
                event_id=candidate.id or 0,
                merged=True,
                status=candidate.status,
                score=candidate.score,
                expire_at=candidate.expire_at,
            )

        event = Event(
            id=None,
            type_code=cmd.type_code,
            source=cmd.source,
            status=EventStatus.ACTIVE,
            location=GeoPoint(lng=cmd.lng, lat=cmd.lat),
            h3_res9=cell9,
            h3_res8=self._h3.cell(cmd.lng, cmd.lat, 8),
            occurred_at=occurred_at,
            created_at=now,
            expire_at=occurred_at + ttl,  # TTL 从观察时刻起算（文档 2.2 初始 TTL 语义）
            last_confirmed_at=None,
            score=cmd.source.base_confidence,
            report_count=0,
            confirm_count=0,
            deny_count=0,
            reporter_uid=cmd.uid,
            road_segment_id=cmd.road_segment_id,
            direction=cmd.direction,
            metadata=cmd.metadata,
            evidence=cmd.evidence,
        )
        event_id = await self._repo.insert_event(event, report_payload)
        return ReportEventResult(
            event_id=event_id,
            merged=False,
            status=event.status,
            score=event.score,
            expire_at=event.expire_at,
        )
