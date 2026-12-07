"""API 集成冒烟：上报判重合并 → 众验裁决 → 召回透出 → 撤回 → TTL 扫描。"""

from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient

# 国贸附近坐标（同一 res9 k-ring 邻域内）
P1 = {"lng": 116.457, "lat": 39.908}
P2 = {"lng": 116.4576, "lat": 39.9083}  # 与 P1 同格/邻格，判重应命中
FAR = {"lng": 116.60, "lat": 39.95}  # 数公里外，判重不应命中


class TestReport:
    async def test_report_creates_event(self, client: AsyncClient) -> None:
        r = await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        assert r.status_code == 201
        body: dict[str, Any] = r.json()
        assert body["merged"] is False
        assert body["status"] == "ACTIVE"
        assert body["score"] == 0.5

    async def test_duplicate_report_merges(self, client: AsyncClient) -> None:
        r1 = await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        r2 = await client.post("/v1/events", json={"type_code": "ACCIDENT", **P2, "uid": 101})
        assert r2.status_code == 201
        b1: dict[str, Any] = r1.json()
        b2: dict[str, Any] = r2.json()
        assert b2["merged"] is True
        assert b2["event_id"] == b1["event_id"]
        assert b2["score"] == 1.0  # 0.5 + 0.5

    async def test_far_report_creates_new(self, client: AsyncClient) -> None:
        await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        r = await client.post("/v1/events", json={"type_code": "ACCIDENT", **FAR, "uid": 101})
        assert r.json()["merged"] is False

    async def test_unknown_type_rejected(self, client: AsyncClient) -> None:
        r = await client.post("/v1/events", json={"type_code": "NOT_A_TYPE", **P1})
        assert r.status_code == 422


class TestVerdict:
    async def _create(self, client: AsyncClient) -> int:
        r = await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        return int(r.json()["event_id"])

    async def test_confirm_increases_score(self, client: AsyncClient) -> None:
        eid = await self._create(client)
        r = await client.post(
            f"/v1/events/{eid}/verdicts",
            json={"uid": 200, "verdict": "CONFIRM", **P1},
        )
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        assert body["score"] == 1.5
        assert body["duplicate"] is False

    async def test_duplicate_verdict_is_idempotent(self, client: AsyncClient) -> None:
        eid = await self._create(client)
        first = await client.post(
            f"/v1/events/{eid}/verdicts", json={"uid": 200, "verdict": "CONFIRM", **P1}
        )
        second = await client.post(
            f"/v1/events/{eid}/verdicts", json={"uid": 200, "verdict": "CONFIRM", **P1}
        )
        assert first.json()["duplicate"] is False
        assert second.json()["duplicate"] is True

    async def test_reporter_self_verdict_no_score(self, client: AsyncClient) -> None:
        eid = await self._create(client)
        r = await client.post(
            f"/v1/events/{eid}/verdicts", json={"uid": 100, "verdict": "CONFIRM", **P1}
        )
        assert r.json()["score"] == 0.5  # weight 0

    async def test_deny_threshold_rejects(self, client: AsyncClient) -> None:
        eid = await self._create(client)
        for uid in (201, 202, 203):
            r = await client.post(
                f"/v1/events/{eid}/verdicts", json={"uid": uid, "verdict": "DENY", **P1}
            )
        assert r.json()["status"] == "REJECTED"

    async def test_event_not_found(self, client: AsyncClient) -> None:
        r = await client.post(
            "/v1/events/999999/verdicts", json={"uid": 200, "verdict": "CONFIRM", **P1}
        )
        assert r.status_code == 404


class TestQuery:
    async def test_route_recall_by_segments(self, client: AsyncClient) -> None:
        """主形态：事件挂在路线上即透出（segment 直连）。"""
        await client.post(
            "/v1/events",
            json={"type_code": "ACCIDENT", **P1, "uid": 100, "road_segment_id": "seg-001"},
        )
        r = await client.post("/v1/route/events", json={"segment_ids": ["seg-001"]})
        body: dict[str, Any] = r.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) >= 1
        feat = body["features"][0]
        assert feat["geometry"]["type"] == "Point"
        assert feat["properties"]["type_code"] == "ACCIDENT"
        assert feat["properties"]["on_route"] is True

    async def test_segment_recall_misses_other_segments(self, client: AsyncClient) -> None:
        await client.post(
            "/v1/events",
            json={"type_code": "ACCIDENT", **P1, "uid": 100, "road_segment_id": "seg-001"},
        )
        r = await client.post("/v1/route/events", json={"segment_ids": ["seg-other"]})
        assert r.json()["features"] == []

    async def test_segment_recall_excludes_unlinked_events(self, client: AsyncClient) -> None:
        """未挂 segment 的事件（无 road_segment_id）不进入直连结果。"""
        await client.post("/v1/events", json={"type_code": "JAM", **P1, "uid": 100})
        r = await client.post("/v1/route/events", json={"segment_ids": ["seg-001"]})
        assert r.json()["features"] == []

    async def test_nearby_corridor_optional(self, client: AsyncClient) -> None:
        """可选周边形态：corridor_m > 0 且提供几何时，无 segment 的事件按走廊命中。"""
        await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        route = [[116.44, 39.90], [116.46, 39.905], [116.48, 39.91]]
        r = await client.post(
            "/v1/route/events",
            json={"segment_ids": ["seg-none"], "route": route, "corridor_m": 600},
        )
        body: dict[str, Any] = r.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) >= 1
        feat = body["features"][0]
        assert feat["properties"]["on_route"] is False
        assert feat["properties"]["distance_m"] <= 600

    async def test_nearby_corridor_degrades_without_route(self, client: AsyncClient) -> None:
        """降级：corridor_m > 0 但未提供几何，仅返回直连结果。"""
        await client.post("/v1/events", json={"type_code": "ACCIDENT", **P1, "uid": 100})
        r = await client.post(
            "/v1/route/events", json={"segment_ids": ["seg-none"], "corridor_m": 600}
        )
        assert r.json()["features"] == []

    async def test_corridor_excludes_far(self, client: AsyncClient) -> None:
        await client.post("/v1/events", json={"type_code": "ACCIDENT", **FAR})
        route = [[116.44, 39.90], [116.46, 39.905]]
        r = await client.post(
            "/v1/route/events",
            json={"segment_ids": ["seg-none"], "route": route, "corridor_m": 300},
        )
        assert r.json()["features"] == []

    async def test_mined_event_weak_expose(self, client: AsyncClient) -> None:
        await client.post(
            "/v1/events",
            json={"type_code": "ROAD_CLOSED", **P1, "source": "MINED",
                  "evidence": {"detour_rate": 0.7}},
        )
        route = [[116.44, 39.90], [116.46, 39.905], [116.48, 39.91]]
        r = await client.post(
            "/v1/route/events",
            json={"segment_ids": ["seg-none"], "route": route, "corridor_m": 800},
        )
        feat = r.json()["features"][0]
        assert feat["properties"]["source"] == "MINED"
        assert feat["properties"]["weak_expose"] is True
        assert feat["properties"]["needs_verification"] is True


class TestLifecycle:
    async def test_withdraw(self, client: AsyncClient) -> None:
        r = await client.post("/v1/events", json={"type_code": "JAM", **P1, "uid": 100})
        eid = int(r.json()["event_id"])
        r = await client.post(f"/v1/events/{eid}/withdraw", json={"uid": 100})
        assert r.json()["status"] == "RESOLVED"

    async def test_ttl_sweep_expires(self, client: AsyncClient, api_app: FastAPI) -> None:
        # occurred_at 置于 3 小时前：JAM TTL 30 分钟早已到期。
        # TTL 扫描是内部定时任务（生产为 pg_cron，原型为后台循环），
        # 直调用例层验证，不经过 HTTP。
        from datetime import UTC, datetime, timedelta

        past = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
        await client.post("/v1/events", json={"type_code": "JAM", **P1, "occurred_at": past})
        container = api_app.state.container
        expired: list[int] = await container.sweep_expired.execute()
        assert len(expired) >= 1
