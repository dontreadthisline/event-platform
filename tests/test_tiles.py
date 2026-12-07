"""瓦片接口测试：GeoJSON FeatureCollection 两分支（Polygon 聚合 / Point 明细）。"""

import math
from typing import Any

from httpx import AsyncClient

P_CENTER = {"lng": 116.457, "lat": 39.930}
P_EAST = {"lng": 116.470, "lat": 39.932}
P_FAR = {"lng": 116.55, "lat": 39.930}


def lnglat_to_tile(lng: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = int((lng + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


class TestTileAggregate:
    async def test_low_zoom_geojson_polygons(self, client: AsyncClient) -> None:
        for p, t in ((P_CENTER, "JAM"), (P_EAST, "ACCIDENT"), (P_FAR, "ACCIDENT")):
            await client.post("/v1/events", json={"type_code": t, **p, "uid": 100})

        z = 8
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) >= 1
        feat = body["features"][0]
        assert feat["geometry"]["type"] == "Polygon"
        ring = feat["geometry"]["coordinates"][0]
        assert len(ring) >= 4  # 六边形至少 6 顶点 + 闭合点
        # 坐标是 [lng, lat] 且在北京范围
        assert 115 < ring[0][0] < 118
        assert 39 < ring[0][1] < 41
        # 聚合属性
        assert feat["properties"]["n"] >= 1
        assert "types" in feat["properties"]

    async def test_empty_tile(self, client: AsyncClient) -> None:
        r = await client.get("/v1/tiles/6/30/20")
        assert r.status_code == 200
        assert r.json()["features"] == []


class TestTileDetail:
    async def test_high_zoom_geojson_points(self, client: AsyncClient) -> None:
        for p, t in ((P_CENTER, "JAM"), (P_EAST, "ACCIDENT")):
            await client.post("/v1/events", json={"type_code": t, **p, "uid": 100})

        z = 14
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) >= 1
        feat = body["features"][0]
        assert feat["geometry"]["type"] == "Point"
        # 坐标 [lng, lat]
        coord = feat["geometry"]["coordinates"]
        assert 116 < coord[0] < 117
        assert 39 < coord[1] < 41
        # 事件属性
        props = feat["properties"]
        assert props["type_code"] in ("JAM", "ACCIDENT")
        assert props["needs_verification"] is True

    async def test_detail_excludes_far(self, client: AsyncClient) -> None:
        far = {"lng": 116.60, "lat": 39.95}
        await client.post("/v1/events", json={"type_code": "JAM", **far})
        z = 14
        x, y = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], z)
        r = await client.get(f"/v1/tiles/{z}/{x}/{y}")
        assert r.json()["features"] == []


class TestTileProtocol:
    async def test_zoom_boundary(self, client: AsyncClient) -> None:
        await client.post("/v1/events", json={"type_code": "JAM", **P_CENTER})
        x12, y12 = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], 12)
        r12 = await client.get(f"/v1/tiles/12/{x12}/{y12}")
        f12 = r12.json()["features"]
        assert f12[0]["geometry"]["type"] == "Polygon"

        x13, y13 = lnglat_to_tile(P_CENTER["lng"], P_CENTER["lat"], 13)
        r13 = await client.get(f"/v1/tiles/13/{x13}/{y13}")
        f13 = r13.json()["features"]
        assert f13[0]["geometry"]["type"] == "Point"

    async def test_invalid_zoom(self, client: AsyncClient) -> None:
        r = await client.get("/v1/tiles/23/0/0")
        assert r.status_code == 422
