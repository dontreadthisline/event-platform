"""用例：瓦片层级查询（文档 3.5，JSON 数据源形态）。

本系统定位为底层数据源：支持瓦片协议（z/x/y → 空间范围），
返回聚合计数或事件列表；完整 MVT 瓦片由上层瓦片服务叠加渲染。
LOD 规则：低层级按 H3 父桶聚合计数，高层级逐事件明细。
"""

from dataclasses import dataclass

from ..domain.event import GeoPoint
from ..domain.ports import Clock, EventRepository, EventTypeCatalog, H3Provider, TileAggRow
from .query_events import EventView

DETAIL_MIN_ZOOM = 13


def zoom_to_resolution(z: int) -> int:
    """瓦片层级到 H3 聚合分辨率的映射（文档 3.5 建议初值）。"""
    if z <= 6:
        return 4
    if z <= 9:
        return 6
    return 8


@dataclass(frozen=True, slots=True)
class TileCellView:
    """聚合分支的单个 H3 桶：计数与类型分布。"""

    cell: int
    resolution: int
    center: GeoPoint
    total: int
    types: dict[str, int]


@dataclass(frozen=True, slots=True)
class TileAggregateView:
    z: int
    x: int
    y: int
    resolution: int
    cells: list[TileCellView]


@dataclass(frozen=True, slots=True)
class TileDetailView:
    z: int
    x: int
    y: int
    views: list[EventView]


TileQueryResult = TileAggregateView | TileDetailView


class TileQueryUseCase:
    def __init__(self, repo: EventRepository, catalog: EventTypeCatalog, clock: Clock, h3: H3Provider) -> None:
        self._repo = repo
        self._catalog = catalog
        self._clock = clock
        self._h3 = h3

    async def execute(self, z: int, x: int, y: int) -> TileQueryResult:
        if z >= DETAIL_MIN_ZOOM:
            events = await self._repo.tile_detail(z, x, y)
            now = self._clock.now()
            views: list[EventView] = []
            for e in events:
                ttl = await self._catalog.ttl_for(e.type_code)
                assert ttl is not None
                views.append(
                    EventView(
                        event=e,
                        distance_m=-1.0,
                        on_route=False,
                        needs_verification=e.needs_verification(ttl, now),
                        weak_expose=e.is_weak_expose(),
                    )
                )
            return TileDetailView(z=z, x=x, y=y, views=views)

        resolution = zoom_to_resolution(z)
        rows: list[TileAggRow] = await self._repo.tile_aggregate(z, x, y, resolution)
        centers: dict[int, GeoPoint] = {}
        totals: dict[int, int] = {}
        types_by_cell: dict[int, dict[str, int]] = {}
        for row in rows:
            if row.cell not in centers:
                centers[row.cell] = self._h3.cell_center(row.cell)
                totals[row.cell] = 0
                types_by_cell[row.cell] = {}
            totals[row.cell] += row.count
            cell_types = types_by_cell[row.cell]
            cell_types[row.type_code] = cell_types.get(row.type_code, 0) + row.count
        cells = [
            TileCellView(
                cell=cell,
                resolution=resolution,
                center=center,
                total=totals[cell],
                types=types_by_cell[cell],
            )
            for cell, center in centers.items()
        ]
        cells.sort(key=lambda c: -c.total)
        return TileAggregateView(z=z, x=x, y=y, resolution=resolution, cells=cells)
