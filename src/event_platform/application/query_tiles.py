"""用例：瓦片层级查询（GeoJSON 数据源形态，文档 3.5）。

服务端直接产出 GeoJSON FeatureCollection：
  聚合分支（z ≤ 12）→ Polygon（H3 六边形边界，h3-py 计算）
  明细分支（z ≥ 13）→ Point（事件坐标）
前端无需 h3-js，source.setData() 一步消费。
"""

from dataclasses import dataclass
from datetime import datetime

from ..domain.event import Event
from ..domain.ports import Clock, EventRepository, EventTypeCatalog, TileAggRow
from .query_events import EventView

DETAIL_MIN_ZOOM = 13


def zoom_to_resolution(z: int) -> int:
    if z <= 6:
        return 4
    if z <= 9:
        return 6
    return 8


@dataclass(frozen=True, slots=True)
class TileAggregateView:
    features: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class TileDetailView:
    features: list[dict[str, object]]


TileQueryResult = TileAggregateView | TileDetailView


def _cell_to_ring(cell: str) -> list[list[float]]:
    """H3 hex cell → GeoJSON 坐标环 [lng, lat][]。"""
    from h3 import cell_to_boundary as _h3_boundary  # pyright: ignore[reportUnknownVariableType, reportAttributeAccessIssue]
    try:
        # h3-py v4 返回 ((lat, lng), ...)，需翻转为 [lng, lat]
        raw = _h3_boundary(cell)  # type: ignore[union-attr, misc]
        ring: list[list[float]] = [[float(lng), float(lat)] for lat, lng in raw]  # type: ignore[misc]
        return ring if len(ring) >= 3 else []
    except Exception:
        return []


class TileQueryUseCase:
    def __init__(self, repo: EventRepository, catalog: EventTypeCatalog, clock: Clock) -> None:
        self._repo = repo
        self._catalog = catalog
        self._clock = clock

    async def execute(self, z: int, x: int, y: int) -> TileQueryResult:
        if z >= DETAIL_MIN_ZOOM:
            events = await self._repo.tile_detail(z, x, y)
            now = self._clock.now()
            features: list[dict[str, object]] = []
            for e in events:
                ttl = await self._catalog.ttl_for(e.type_code)
                assert ttl is not None
                features.append(self._event_to_feature(e, ttl, now))
            return TileDetailView(features=features)

        resolution = zoom_to_resolution(z)
        rows: list[TileAggRow] = await self._repo.tile_aggregate(z, x, y, resolution)
        features = []
        for r in rows:
            ring = _cell_to_ring(r.cell)
            if not ring:
                continue
            features.append({
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": {"n": r.total, "types": r.types},
            })
        return TileAggregateView(features=features)

    def _event_to_feature(self, e: Event, ttl: object, now: datetime) -> dict[str, object]:
        ev = EventView(
            event=e,
            distance_m=-1.0,
            on_route=False,
            needs_verification=e.needs_verification(ttl, now),  # type: ignore[arg-type]
            weak_expose=e.is_weak_expose(),
        )
        return {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [e.location.lng, e.location.lat],
            },
            "properties": {
                "event_id": e.id,
                "type_code": e.type_code,
                "source": e.source.value,
                "status": e.status.value,
                "score": round(e.score, 3),
                "expire_at": e.expire_at.isoformat(),
                "needs_verification": ev.needs_verification,
                "weak_expose": ev.weak_expose,
            },
        }
