"""接口层：瓦片协议路由（JSON 数据源形态，供上层瓦片服务叠加）。"""

from typing import Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel

from ...application.query_tiles import TileAggregateView
from ..deps import Container
from .events import EventItem, get_container

router = APIRouter(prefix="/v1")


class TileCellItem(BaseModel):
    """聚合分支的单桶：cell、桶中心、计数与类型分布。"""

    cell: int
    resolution: int
    lng: float
    lat: float
    total: int
    types: dict[str, int]


class TileAggregateResponse(BaseModel):
    z: int
    x: int
    y: int
    mode: Literal["aggregate"]
    resolution: int
    cells: list[TileCellItem]


class TileDetailResponse(BaseModel):
    z: int
    x: int
    y: int
    mode: Literal["detail"]
    count: int
    items: list[EventItem]


TileResponse = TileAggregateResponse | TileDetailResponse


@router.get("/tiles/{z}/{x}/{y}")
async def query_tile(
    z: int = Path(ge=0, le=22),
    x: int = Path(ge=0),
    y: int = Path(ge=0),
    c: Container = Depends(get_container),
) -> TileResponse:
    result = await c.query_tile.execute(z, x, y)
    if isinstance(result, TileAggregateView):
        return TileAggregateResponse(
            z=result.z,
            x=result.x,
            y=result.y,
            mode="aggregate",
            resolution=result.resolution,
            cells=[
                TileCellItem(
                    cell=cell.cell,
                    resolution=cell.resolution,
                    lng=cell.center.lng,
                    lat=cell.center.lat,
                    total=cell.total,
                    types=cell.types,
                )
                for cell in result.cells
            ],
        )
    detail = result  # narrow 后为 TileDetailView
    return TileDetailResponse(
        z=detail.z,
        x=detail.x,
        y=detail.y,
        mode="detail",
        count=len(detail.views),
        items=[EventItem.from_view(v) for v in detail.views],
    )
