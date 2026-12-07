"""接口层：事件路由（上报、查询、路线召回、撤回、TTL 扫描）。

请求与响应全部为 pydantic 模型：schema 校验、OpenAPI 文档、
序列化由框架统一处理，接口层不手拼 dict。
"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ...application.query_events import EventView
from ...application.report_event import ReportEventCommand
from ...domain.event import Event, EventSource, GeoPoint
from ...domain.exceptions import EventNotFound
from ...domain.ports import Clock
from ..deps import Container

router = APIRouter(prefix="/v1")


def get_container(request: Request) -> Container:
    container: Container | None = getattr(request.app.state, "container", None)
    assert container is not None, "application not initialized"
    return container


def _utc(dt: datetime | None, clock: Clock) -> datetime:
    if dt is None:
        return clock.now()
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


# ------------------------------------------------------------------
# 响应模型
# ------------------------------------------------------------------


class EventItem(BaseModel):
    """透出条目（详情 / 列表 / 路线召回共用）。"""

    event_id: int
    type_code: str
    source: str
    status: str
    lng: float
    lat: float
    score: float
    report_count: int
    confirm_count: int
    deny_count: int
    occurred_at: datetime
    created_at: datetime
    expire_at: datetime
    on_route: bool
    needs_verification: bool
    weak_expose: bool
    distance_m: float
    metadata: dict[str, object] | None = None

    @classmethod
    def from_view(cls, view: EventView) -> EventItem:
        e: Event = view.event
        return cls(
            event_id=e.id or 0,
            type_code=e.type_code,
            source=e.source.value,
            status=e.status.value,
            lng=e.location.lng,
            lat=e.location.lat,
            score=round(e.score, 3),
            report_count=e.report_count,
            confirm_count=e.confirm_count,
            deny_count=e.deny_count,
            occurred_at=e.occurred_at,
            created_at=e.created_at,
            expire_at=e.expire_at,
            on_route=view.on_route,
            needs_verification=view.needs_verification,
            weak_expose=view.weak_expose,
            distance_m=view.distance_m,
            metadata=e.metadata,
        )


class EventListResponse(BaseModel):
    count: int
    items: list[EventItem]


class ReportEventResponse(BaseModel):
    event_id: int
    merged: bool
    status: str
    score: float
    expire_at: datetime


class WithdrawResponse(BaseModel):
    event_id: int
    status: str


# ------------------------------------------------------------------
# 请求模型
# ------------------------------------------------------------------


class ReportEventRequest(BaseModel):
    type_code: str = Field(min_length=1, max_length=32)
    lng: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    source: Literal["USER", "MINED", "PARTNER"] = "USER"
    occurred_at: datetime | None = None
    uid: int | None = None
    road_segment_id: str | None = None
    direction: int | None = Field(default=None, ge=0, le=255)
    metadata: dict[str, object] | None = None
    evidence: dict[str, object] | None = None


class RouteRecallRequest(BaseModel):
    """路线召回：主形态 segment_ids（路线 segment 序列，直连透出路上的事件）；
    可选周边：corridor_m > 0 且提供 route 几何时启用走廊扩展，
    未提供几何自动降级为仅直连。"""

    segment_ids: list[str] = Field(min_length=1)
    route: list[tuple[float, float]] | None = Field(default=None, min_length=2)
    corridor_m: int = Field(default=0, ge=0, le=5000)


class WithdrawRequest(BaseModel):
    uid: int


# ------------------------------------------------------------------
# POST /v1/events — 上报（判重合并）
# ------------------------------------------------------------------


@router.post("/events", status_code=201)
async def report_event(
    body: ReportEventRequest, c: Container = Depends(get_container)
) -> ReportEventResponse:
    occurred = _utc(body.occurred_at, c.clock)
    result = await c.report_events.execute(
        ReportEventCommand(
            type_code=body.type_code,
            lng=body.lng,
            lat=body.lat,
            source=EventSource(body.source),
            occurred_at=occurred,
            uid=body.uid,
            road_segment_id=body.road_segment_id,
            direction=body.direction,
            metadata=body.metadata,
            evidence=body.evidence,
        )
    )
    return ReportEventResponse(
        event_id=result.event_id,
        merged=result.merged,
        status=result.status.value,
        score=round(result.score, 3),
        expire_at=result.expire_at,
    )


# ------------------------------------------------------------------
# GET /v1/events/{id} — 详情
# ------------------------------------------------------------------


@router.get("/events/{event_id}")
async def get_event(event_id: int, c: Container = Depends(get_container)) -> EventItem:
    event = await c.repo.get(event_id)
    if event is None:
        raise EventNotFound(event_id)
    ttl = await c.catalog.ttl_for(event.type_code)
    assert ttl is not None
    view = EventView(
        event=event,
        distance_m=-1.0,
        on_route=False,
        needs_verification=event.needs_verification(ttl, c.clock.now()),
        weak_expose=event.is_weak_expose(),
    )
    return EventItem.from_view(view)


# ------------------------------------------------------------------
# POST /v1/route/events — 路线召回（主：segment 直连；可选：周边走廊）
# ------------------------------------------------------------------


@router.post("/route/events")
async def route_recall(
    body: RouteRecallRequest, c: Container = Depends(get_container)
) -> dict[str, object]:
    """GeoJSON FeatureCollection：路线召回的事件点要素。"""
    points = (
        [GeoPoint(lng=lng, lat=lat) for lng, lat in body.route] if body.route is not None else None
    )
    views = await c.route_recall.execute(
        segment_ids=body.segment_ids,
        route=points,
        corridor_m=float(body.corridor_m),
    )
    features: list[dict[str, object]] = []
    for v in views:
        e = v.event
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [e.location.lng, e.location.lat]},
            "properties": {
                "event_id": e.id,
                "type_code": e.type_code,
                "source": e.source.value,
                "status": e.status.value,
                "score": round(e.score, 3),
                "on_route": v.on_route,
                "needs_verification": v.needs_verification,
                "weak_expose": v.weak_expose,
                "distance_m": v.distance_m,
                "expire_at": e.expire_at.isoformat(),
            },
        })
    return {"type": "FeatureCollection", "features": features}


# ------------------------------------------------------------------
# POST /v1/events/{id}/withdraw — 上报者撤回
# ------------------------------------------------------------------


@router.post("/events/{event_id}/withdraw")
async def withdraw(
    event_id: int, body: WithdrawRequest, c: Container = Depends(get_container)
) -> WithdrawResponse:
    result = await c.withdraw_event.execute(event_id, body.uid)
    return WithdrawResponse(event_id=event_id, status=result.status.value)
