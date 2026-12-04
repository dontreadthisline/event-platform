"""用例：路线召回（文档 3.4，主形态 + 可选周边）。

路线召回（主形态，优先实现）：传入路线的 segment 序列，
准确透出挂在该路线上的事件——整数 JOIN，事件挂路即命中。

道路周边召回（可选增强）：corridor_m > 0 且调用方提供路线几何时，
在路线两侧 corridor 米范围内扩展召回（H3 粗筛 + ST_DWithin 精筛）；
未提供路线几何时自动降级为仅路线直连。

响应中 on_route 标记区分两类事件（路上的在前，周边的在后）。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from ..domain.event import EXPOSE_THRESHOLD, Event, GeoPoint
from ..domain.ports import Clock, EventRepository, EventTypeCatalog, H3Provider
from ..domain.scoring import haversine_m


@dataclass(frozen=True, slots=True)
class EventView:
    """透出视图：事件聚合 + 查询上下文（路上/周边、待验证标记、弱透出标记）。"""

    event: Event
    distance_m: float
    on_route: bool
    needs_verification: bool
    weak_expose: bool

    @property
    def expose_priority(self) -> tuple[int, int, float]:
        """路上的在前、周边在后；同类内正常透出在前，弱透出（MINED 低分）置底。"""
        return (
            0 if self.on_route else 1,
            0 if self.event.score >= EXPOSE_THRESHOLD else 1,
            -self.event.score,
        )


def discretize(points: Sequence[GeoPoint], max_segment_m: float = 250.0) -> list[GeoPoint]:
    """路线离散化：相邻点过远时插值补采样点，保证覆盖沿途 H3 格子。"""
    if not points:
        return []
    out: list[GeoPoint] = [points[0]]
    for prev, cur in zip(points, points[1:]):
        seg = haversine_m(prev, cur)
        if seg <= max_segment_m:
            out.append(cur)
            continue
        n = int(seg / max_segment_m) + 1
        for i in range(1, n + 1):
            t = i / n
            out.append(GeoPoint(lng=prev.lng + (cur.lng - prev.lng) * t, lat=prev.lat + (cur.lat - prev.lat) * t))
    return out


def to_linestring_wkt(points: Sequence[GeoPoint]) -> str:
    return "LINESTRING(" + ", ".join(f"{p.lng} {p.lat}" for p in points) + ")"


class RouteRecallUseCase:
    """路线召回：主形态 segment 直连；可选周边走廊（可降级）。"""

    def __init__(self, repo: EventRepository, catalog: EventTypeCatalog, clock: Clock, h3: H3Provider) -> None:
        self._repo = repo
        self._catalog = catalog
        self._clock = clock
        self._h3 = h3

    async def execute(
        self,
        segment_ids: list[str],
        route: Sequence[GeoPoint] | None = None,
        corridor_m: float = 0.0,
    ) -> list[EventView]:
        # 主形态：segment 直连（准确透出路线上的事件）
        on_route_rows = await self._repo.route_recall_by_segments(segment_ids)
        views = await self._to_views(on_route_rows, on_route=True)

        # 可选周边：corridor_m > 0 且提供路线几何；否则降级为仅直连
        if corridor_m > 0 and route is not None and len(route) >= 2:
            sampled = discretize(route)
            cells9: set[int] = set()
            cells8: set[int] = set()
            for p in sampled:
                cells9.update(self._h3.disk(self._h3.cell(p.lng, p.lat, 9), 1))
                cells8.update(self._h3.disk(self._h3.cell(p.lng, p.lat, 8), 1))
            wkt = to_linestring_wkt(route)
            near_rows = await self._repo.route_recall(list(cells9), list(cells8), wkt, corridor_m)
            seen = {v.event.id for v in views}
            for event, dist in near_rows:
                if event.id not in seen:
                    views.extend(await self._to_views([(event, dist)], on_route=False))

        views.sort(key=lambda v: (v.expose_priority, v.distance_m))
        return views

    async def _to_views(self, rows: list[tuple[Event, float]], on_route: bool) -> list[EventView]:
        now = self._clock.now()
        views: list[EventView] = []
        for event, dist in rows:
            ttl = await self._catalog.ttl_for(event.type_code)
            assert ttl is not None
            views.append(
                EventView(
                    event=event,
                    distance_m=round(dist, 1),
                    on_route=on_route,
                    needs_verification=event.needs_verification(ttl, now),
                    weak_expose=event.is_weak_expose(),
                )
            )
        return views
