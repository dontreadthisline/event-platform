"""事件灌库：点位池 -> eventplatform_bench 库的 A/B/C 档压测数据。

档位（活跃事件 / 终态背景）：
  A  10,000 / 20,000   —— 文档基线容量
  B  50,000 / 50,000   —— 北京点位池全量（极限场景）
  C  100,000 / 200,000 —— 超设计容量（点位 + 高斯抖动复制），验证部分索引选择性

事件属性分布贴近真实：类型按权重、来源 USER 主导、score 指数分布
（多数低分、少数高热）、occurred_at 过去 24h、线性事件挂在 segment 上。
"""

import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psycopg

from event_platform.infrastructure.h3_provider import H3PyProvider

from .osm_source import Point, Segment, load_points, load_segments

BENCH_DSN = "postgresql://localhost:5432/eventplatform_bench"

#: 事件类型权重（贴近城市真实分布）
TYPE_WEIGHTS: list[tuple[str, float]] = [
    ("JAM", 0.30), ("ACCIDENT", 0.15), ("POLICE", 0.12), ("CONTROL", 0.10),
    ("HAZARD", 0.10), ("CONSTRUCTION", 0.08), ("WEATHER", 0.05),
    ("EVENT", 0.05), ("ROAD_CLOSED", 0.05),
]
TYPE_TTL_MIN: dict[str, float] = {
    "JAM": 30, "ACCIDENT": 90, "POLICE": 30, "CONTROL": 720,
    "HAZARD": 60, "CONSTRUCTION": 10080, "WEATHER": 120,
    "EVENT": 1440, "ROAD_CLOSED": 1440,
}
SOURCE_WEIGHTS: list[tuple[str, float]] = [("USER", 0.85), ("MINED", 0.10), ("PARTNER", 0.05)]

H3 = H3PyProvider()


@dataclass(frozen=True, slots=True)
class Tier:
    name: str
    active: int
    terminal: int
    jitter_m: float = 0.0  # C 档点位抖动半径


TIERS = {
    "A": Tier("A", 10_000, 20_000),
    "B": Tier("B", 50_000, 50_000),
    "C": Tier("C", 100_000, 200_000, jitter_m=60.0),
}


def _weighted(rng: random.Random, weights: list[tuple[str, float]]) -> str:
    r = rng.random()
    acc = 0.0
    for value, w in weights:
        acc += w
        if r <= acc:
            return value
    return weights[-1][0]


def _jitter(rng: random.Random, p: Point, radius_m: float) -> Point:
    if radius_m <= 0:
        return p
    d = rng.uniform(0, radius_m)
    bearing = rng.uniform(0, 2 * math.pi)
    dlat = d * 0.00000899  # 米 -> 度
    dlng = d * 0.00000899 / max(0.01, math.cos(math.radians(p[1])))
    return (p[0] + dlng * math.cos(bearing), p[1] + dlat * math.sin(bearing))


def _point_on_segment(rng: random.Random, seg: Segment) -> Point:
    i = rng.randrange(len(seg.points) - 1)
    a, b = seg.points[i], seg.points[i + 1]
    t = rng.random()
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _make_rows(
    points: list[Point], segments: list[Segment], rng: random.Random, count: int,
    jitter_m: float, status: str, now: datetime,
) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    terminal = status != "ACTIVE"
    for _ in range(count):
        # 位置：线性事件取 segment 上的点，其余取点位池（可抖动）
        seg: Segment | None = None
        if segments and rng.random() < 0.30:
            seg = rng.choice(segments)
            lng, lat = _point_on_segment(rng, seg)
        else:
            base = points[rng.randrange(len(points))]
            lng, lat = _jitter(rng, base, jitter_m)
        type_code = _weighted(rng, TYPE_WEIGHTS)
        source = _weighted(rng, SOURCE_WEIGHTS)
        ttl_min = TYPE_TTL_MIN[type_code]
        if terminal:
            # 终态：created 于 1-7 天前，早已消亡
            created = now - timedelta(days=rng.uniform(1, 7))
            occurred = created
            expire = occurred + timedelta(minutes=ttl_min)
            last_confirmed = occurred + timedelta(minutes=rng.uniform(0, ttl_min / 3))
            score = round(rng.expovariate(0.8), 2)
            confirm = int(score)
            deny = 0 if confirm > 0 else rng.randint(0, 2)
            status_value = "EXPIRED" if rng.random() < 0.8 else ("REJECTED" if rng.random() < 0.5 else "RESOLVED")
        else:
            # 活跃：occurred 于 TTL 前段内，expire 在未来
            ttl = timedelta(minutes=ttl_min)
            occurred = now - timedelta(minutes=rng.uniform(0, ttl_min * 0.5))
            created = occurred
            expire = occurred + ttl
            last_confirmed = occurred if rng.random() < 0.4 else None
            score = round(min(rng.expovariate(0.7), 8.0), 2)
            confirm = int(score)
            deny = 0
            status_value = "ACTIVE"
        rows.append((
            type_code, source, status_value,
            f"SRID=4326;POINT({lng} {lat})",
            H3.cell(lng, lat, 9), H3.cell(lng, lat, 8),
            seg.segment_id if seg is not None else None,
            rng.randrange(256),
            occurred, created, expire, last_confirmed,
            score, rng.randint(0, 3), max(0, confirm), deny,
            rng.randrange(1, 10_000_000),
        ))
    return rows


_COPY_SQL = """
    COPY evt.event (
        type_code, source, status, geom, h3_res9, h3_res8, road_segment_id,
        direction, occurred_at, created_at, expire_at, last_confirmed_at,
        score, report_count, confirm_count, deny_count, reporter_uid
    ) FROM STDIN
"""


def seed_tier(tier: Tier, dsn: str = BENCH_DSN, truncate: bool = True) -> dict[str, object]:
    """灌入指定档位（活跃 + 终态），返回统计。"""
    points = load_points()
    segments = load_segments()
    rng = random.Random(20261202)
    now = datetime.now(UTC)

    active_rows = _make_rows(points, segments, rng, tier.active, tier.jitter_m, "ACTIVE", now)
    terminal_rows = _make_rows(points, segments, rng, tier.terminal, tier.jitter_m, "EXPIRED", now)

    with psycopg.connect(dsn, autocommit=True) as conn:
        if truncate:
            conn.execute("TRUNCATE evt.outbox, evt.event_report, evt.event_verdict, evt.event RESTART IDENTITY CASCADE")
        for rows in (active_rows, terminal_rows):
            with conn.cursor().copy(_COPY_SQL) as copy:
                for row in rows:
                    copy.write_row(row)
        # 大批量 COPY 后刷新统计信息，避免规划器选错计划
        conn.execute("ANALYZE evt.event")

    stats: dict[str, object] = {
        "tier": tier.name,
        "active": tier.active,
        "terminal": tier.terminal,
        "total": tier.active + tier.terminal,
    }
    print(f"[seed] {stats}")
    return stats


if __name__ == "__main__":
    import sys

    tier_name = sys.argv[1] if len(sys.argv) > 1 else "A"
    seed_tier(TIERS[tier_name])
