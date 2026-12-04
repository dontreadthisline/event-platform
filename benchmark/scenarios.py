"""压测场景：各接口的请求生成器（业务分布可控）。

分布模型：
  - 上报热点：80% 请求集中在 20% 点位（Top-K 池），判重命中率随之上升；
  - 众验：验证者位置取事件附近（高权重 1.0）与远处（0.2）混合；
  - 瓦片：80% 热点瓦片（城市中心）+ 20% 随机（模拟地图平移缩放局部性）；
  - 混合负载：读 7 : 写 3。
"""

import math
import random
from collections.abc import Awaitable, Callable

from .osm_source import Point, load_points, load_segments
from .routes import chained_route, random_slice

Scenario = Callable[[random.Random], Awaitable[tuple[str, object]]]

# 上报者/验证者 id 空间
UID_MAX = 5_000_000

#: 城市中心（用于瓦片热点与热点上报锚点）
CITY_CENTER: Point = (116.407, 39.904)


def _tile_of(lng: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = int((lng + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return x, y


class ScenarioBuilder:
    """预加载共享数据（点位池、路线池、事件 id 池），生成各场景工厂。"""

    def __init__(self, active_count: int) -> None:
        self.points = load_points()
        self.segments = load_segments()
        rng = random.Random(2026)
        # 热点上报池：点位池前 20%（确定性排序取 Top-K）
        self.hot_points = self.points[: max(1, len(self.points) // 5)]
        # 事件 id 池：当前活跃事件 id 范围
        self.active_ids = list(range(1, active_count + 1))
        # 路线池：预生成（截取 2/10/30km 三档 + 拼接路线）
        self.routes_2k = [random_slice(self.segments, rng, 2_000) for _ in range(50)]
        self.routes_10k = [random_slice(self.segments, rng, 10_000) for _ in range(50)]
        self.routes_30k = [random_slice(self.segments, rng, 30_000) for _ in range(30)]
        self.routes_chain = [chained_route(self.segments, rng, n_legs=3, leg_m=4_000) for _ in range(30)]
        # segment id 池（直连主形态）
        self.segment_id_pool = [str(s_.segment_id) for s_ in self.segments]
        # 热点瓦片（城市中心附近各层级）
        self.hot_tiles = {
            z: [_tile_of(CITY_CENTER[0] + dx, CITY_CENTER[1] + dy, z)
                for dx, dy in ((0, 0), (0.01, 0), (0, 0.01), (-0.01, 0), (0, -0.01), (0.01, 0.01))]
            for z in (8, 11, 14)
        }
        # 随机瓦片（北京矩形内）
        self.random_tiles = {
            z: [_tile_of(lng, lat, z)
                for lng, lat in random.sample(self.points, 20)]
            for z in (8, 11, 14)
        }

    # ------------------------------------------------------------------
    # 上报场景
    # ------------------------------------------------------------------

    def report_uniform(self) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            lng, lat = self.points[rng.randrange(len(self.points))]
            return "/v1/events", {
                "type_code": "JAM", "lng": lng, "lat": lat,
                "uid": rng.randrange(1, UID_MAX),
            }
        return factory

    def report_hotspot(self) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            if rng.random() < 0.8:
                lng, lat = self.hot_points[rng.randrange(len(self.hot_points))]
            else:
                lng, lat = self.points[rng.randrange(len(self.points))]
            return "/v1/events", {
                "type_code": "ACCIDENT", "lng": lng, "lat": lat,
                "uid": rng.randrange(1, UID_MAX),
            }
        return factory

    def report_mined(self) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            lng, lat = self.points[rng.randrange(len(self.points))]
            return "/v1/events", {
                "type_code": "ROAD_CLOSED", "lng": lng, "lat": lat,
                "source": "MINED", "evidence": {"detour_rate": round(rng.random(), 2)},
            }
        return factory

    # ------------------------------------------------------------------
    # 众验场景
    # ------------------------------------------------------------------

    def verdict_spread(self) -> Scenario:
        """验证者位置就在事件附近（权重 1.0）——需要先知道事件位置，用预生成的热点事件近似。"""
        hot = self.hot_points[:200]

        async def factory(rng: random.Random) -> tuple[str, object]:
            event_id = self.active_ids[rng.randrange(len(self.active_ids))]
            lng, lat = hot[rng.randrange(len(hot))]
            kind = "CONFIRM" if rng.random() < 0.75 else "DENY"
            return f"/v1/events/{event_id}/verdicts", {
                "uid": rng.randrange(1, UID_MAX), "verdict": kind, "lng": lng, "lat": lat,
            }
        return factory

    def verdict_hot_event(self, hot_event_id: int) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            lng, lat = self.hot_points[rng.randrange(len(self.hot_points))]
            return f"/v1/events/{hot_event_id}/verdicts", {
                "uid": rng.randrange(1, UID_MAX), "verdict": "CONFIRM", "lng": lng, "lat": lat,
            }
        return factory

    # ------------------------------------------------------------------
    # 查询场景
    # ------------------------------------------------------------------

    def route_segment(self) -> Scenario:
        """主形态：segment 直连（整数 JOIN）。"""
        async def factory(rng: random.Random) -> tuple[str, object]:
            ids = rng.sample(self.segment_id_pool, k=rng.randint(5, 15))
            return "/v1/route/events", {"segment_ids": ids}
        return factory

    def detail(self) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            event_id = self.active_ids[rng.randrange(len(self.active_ids))]
            return f"/v1/events/{event_id}", None
        return factory

    def route_recall(self, routes_key: str, corridor_m: int = 500) -> Scenario:
        routes = {
            "2k": self.routes_2k, "10k": self.routes_10k,
            "30k": self.routes_30k, "chain": self.routes_chain,
        }[routes_key]

        async def factory(rng: random.Random) -> tuple[str, object]:
            route, sid = routes[rng.randrange(len(routes))]
            return "/v1/route/events", {
                "segment_ids": [str(sid)],
                "route": [list(p) for p in route],
                "corridor_m": corridor_m,
            }
        return factory

    def tile(self, z: int) -> Scenario:
        async def factory(rng: random.Random) -> tuple[str, object]:
            if rng.random() < 0.8:
                x, y = self.hot_tiles[z][rng.randrange(len(self.hot_tiles[z]))]
            else:
                x, y = self.random_tiles[z][rng.randrange(len(self.random_tiles[z]))]
            return f"/v1/tiles/{z}/{x}/{y}", None
        return factory

    # ------------------------------------------------------------------
    # 混合负载（读 7 : 写 3）
    # ------------------------------------------------------------------

    def mixed(self) -> Scenario:
        reads: list[Scenario] = [
            self.route_segment(),
            self.detail(),
            self.tile(11),
            self.route_recall("10k"),
        ]
        writes: list[Scenario] = [
            self.report_uniform(),
            self.verdict_spread(),
        ]

        async def factory(rng: random.Random) -> tuple[str, object]:
            if rng.random() < 0.7:
                pick = reads[rng.randrange(len(reads))]
            else:
                pick = writes[rng.randrange(len(writes))]
            return await pick(rng)
        return factory
