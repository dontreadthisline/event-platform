"""接口层：瓦片协议路由（GeoJSON 数据源形态，供上层瓦片服务/前端直接消费）。

聚合分支（z ≤ 12）：H3 六边形 Polygon FeatureCollection（服务端预计算边界）
明细分支（z ≥ 13）：事件点 Point FeatureCollection
"""

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel

from ...application.query_tiles import TileAggregateView, TileDetailView
from ..deps import Container
from .events import get_container

router = APIRouter(prefix="/v1")


class TileCellItem(BaseModel):
    """聚合分支的单个 Feature properties。"""

    n: int
    types: dict[str, int]


class TileAggregateResponse(BaseModel):
    """GeoJSON FeatureCollection：六边形面要素。"""

    type: str = "FeatureCollection"
    features: list[dict[str, object]]


class TileDetailResponse(BaseModel):
    """GeoJSON FeatureCollection：事件点要素。"""

    type: str = "FeatureCollection"
    features: list[dict[str, object]]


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
        return TileAggregateResponse(features=result.features)
    detail: TileDetailView = result
    return TileDetailResponse(features=detail.features)
