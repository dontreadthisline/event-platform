"""瓦片接口测试：LOD 两分支（低层级聚合 / 高层级明细）与协议参数。"""

import math
from typing import Any

from httpx import AsyncClient

# 同一 z8 瓦片中部（避开 39.908-39.910 处的瓦片边界）的两个近点 + 一个远点（跨 res6 桶）
P_CENTER = {"lng": 116.457, "lat": 39.930}
P_EAST = {"lng": 116.470, "lat": 39.932}
P_FAR = {"lng": 116.550, "lat": 39.930}


def lnglat_to_tile(lng: float, lat: float, z: int) -> tuple[int, int]:
    """Web Mercator 瓦片坐标（与 ST_TileEnvelope 同一套约定）。"""
    n = 2**z
    x = int((lng + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


class TestTileAggregate:
    async def test_low_zoom_aggregates_by_h3_parent(self, client: AsyncClient) -> None:
        for p, t in ((P_CENTER, "JAM"), (P_EAST, "JAM"), (P_FAR, "ACCIDENT")):
            await client.post("/v1/events", json={"type_code": t, **p, "uid": 100})

        z = 8
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        assert body["mode"] == "aggregate"
        assert body["resolution"] == 6
        assert len(body["cells"]) >= 2  # 三个点分布在多个 res6 桶
        total = sum(cell["total"] for cell in body["cells"])
        assert total == 3
        # 类型分布聚合正确：JAM=2, ACCIDENT=1
        merged: dict[str, int] = {}
        for cell in body["cells"]:
            for k, v in cell["types"].items():
                merged[k] = merged.get(k, 0) + v
        assert merged == {"JAM": 2, "ACCIDENT": 1}

    async def test_empty_tile_returns_no_cells(self, client: AsyncClient) -> None:
        # 大洋上的空瓦片（z=6, x=0, y=0 位于太平洋区域）
        r = await client.get("/v1/tiles/6/30/20")
        assert r.status_code == 200
        assert r.json()["cells"] == []


class TestTileDetail:
    async def test_high_zoom_returns_event_items(self, client: AsyncClient) -> None:
        for p, t in ((P_CENTER, "JAM"), (P_EAST, "ACCIDENT")):
            await client.post("/v1/events", json={"type_code": t, **p, "uid": 100})

        z = 14
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        assert body["mode"] == "detail"
        assert body["count"] >= 1
        item = body["items"][0]
        assert item["type_code"] in ("JAM", "ACCIDENT")
        assert item["needs_verification"] is True

    async def test_detail_excludes_far_events(self, client: AsyncClient) -> None:
        far = {"lng": 116.60, "lat": 39.95}
        await client.post("/v1/events", json={"type_code": "JAM", **far})
        z = 14
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.json()["count"] == 0


class TestTileProtocol:
    async def test_zoom_boundary_12_vs_13(self, client: AsyncClient) -> None:
        await client.post("/v1/events", json={"type_code": "JAM", **P_CENTER})
        x12, y12 = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], 12)
        r12 = await client.get(f"/v1/tiles/12/{x12}/{y12}")
        assert r12.json()["mode"] == "aggregate"

        x13, y13 = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], 13)
        r13 = await client.get(f"/v1/tiles/13/{x13}/{y13}")
        assert r13.json()["mode"] == "detail"

    async def test_invalid_zoom_rejected(self, client: AsyncClient) -> None:
        r = await client.get("/v1/tiles/23/0/0")
        assert r.status_code == 422
