"""随机路线生成：基于道路 segment 的弧长截取与多段拼接。

形态对齐设计文档 3.4 的路线入参：polyline 点串。
segment_id -> 点串的映射由 osm_source.Segment 承载；
本模块在其上生成两类路线：
  单段截取（random_slice）——模拟短途行程；
  多段拼接（chained_route）——端点最近邻拼接，模拟跨道路的真实路线形态。
"""

import random

from event_platform.domain.geometry import GeoPoint
from event_platform.domain.scoring import haversine_m

from .osm_source import Point, Segment


def _haversine(a: Point, b: Point) -> float:
    return haversine_m(GeoPoint(lng=a[0], lat=a[1]), GeoPoint(lng=b[0], lat=b[1]))


def cumulative_lengths(points: list[Point]) -> list[float]:
    """折线累积弧长（米），首元素为 0。"""
    cum = [0.0]
    for a, b in zip(points, points[1:]):
        cum.append(cum[-1] + _haversine(a, b))
    return cum


def _interp(points: list[Point], cum: list[float], i: int, target_m: float) -> Point:
    """在第 i 段上按弧长目标插值。"""
    seg_len = cum[i + 1] - cum[i]
    t = 0.0 if seg_len <= 0 else (target_m - cum[i]) / seg_len
    a, b = points[i], points[i + 1]
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _locate(cum: list[float], target_m: float) -> int:
    """target_m 所在的段下标（最后一个满足 cum[i] <= target 的 i）。"""
    for i in range(len(cum) - 1):
        if cum[i] <= target_m <= cum[i + 1]:
            return i
    return len(cum) - 2


def slice_by_arclength(points: list[Point], start_m: float, length_m: float) -> list[Point]:
    """按弧长截取 [start_m, start_m+length_m] 的子折线（端点插值，恒 >= 2 点）。"""
    cum = cumulative_lengths(points)
    total = cum[-1]
    if total <= 0 or len(points) < 2:
        return list(points)
    start_m = max(0.0, min(start_m, total))
    end_m = min(start_m + length_m, total)
    if end_m <= start_m:
        end_m = min(start_m + 1.0, total)
        start_m = max(0.0, end_m - 1.0)

    i0, i1 = _locate(cum, start_m), _locate(cum, end_m)
    out: list[Point] = [_interp(points, cum, i0, start_m)]
    for j in range(i0 + 1, i1 + 1):
        out.append(points[j])
    out.append(_interp(points, cum, i1, end_m))
    # 去除插值端点与顶点重合
    dedup: list[Point] = [out[0]]
    for p in out[1:]:
        if abs(p[0] - dedup[-1][0]) > 1e-9 or abs(p[1] - dedup[-1][1]) > 1e-9:
            dedup.append(p)
    return dedup if len(dedup) >= 2 else list(points[:2])


def random_slice(segments: list[Segment], rng: random.Random, length_m: float) -> tuple[list[Point], int]:
    """随机选一条足够长的道路，随机起点截取 length_m：返回 (点串, segment_id)。"""
    candidates = [s for s in segments if s.length_m >= length_m]
    if not candidates:
        seg = rng.choice(segments)
        return list(seg.points), seg.segment_id
    seg = rng.choice(candidates)
    max_start = seg.length_m - length_m
    start = rng.uniform(0, max_start) if max_start > 0 else 0.0
    return slice_by_arclength(seg.points, start, length_m), seg.segment_id


def _nearest_end(seg: Segment, ref: Point) -> Point:
    """道路两端点中离 ref 较近的一端。"""
    first, last = seg.points[0], seg.points[-1]
    return first if _haversine(first, ref) <= _haversine(last, ref) else last


def chained_route(
    segments: list[Segment],
    rng: random.Random,
    n_legs: int = 2,
    leg_m: float = 3000.0,
) -> tuple[list[Point], list[int]]:
    """多段拼接路线：每段从上一段末端最近的道路截取，返回 (点串, segment_id 序列)。"""
    first_route, first_id = random_slice(segments, rng, leg_m)
    route_points: list[Point] = list(first_route)
    used_ids: list[int] = [first_id]
    for _ in range(n_legs - 1):
        end = route_points[-1]
        rest = [s for s in segments if s.segment_id not in used_ids]
        if not rest:
            break
        next_seg = min(rest, key=lambda s: _haversine(_nearest_end(s, end), end))
        # 从靠近端点一侧截取
        start_m = 0.0 if _haversine(next_seg.points[0], end) <= _haversine(next_seg.points[-1], end) else max(0.0, next_seg.length_m - leg_m)
        leg = slice_by_arclength(next_seg.points, start_m, leg_m)
        # 拼接（跳过与当前末尾几乎重合的首点）
        if _haversine(leg[0], end) < 5.0:
            leg = leg[1:]
        route_points.extend(leg)
        used_ids.append(next_seg.segment_id)
    return route_points, used_ids


def route_length_m(route: list[Point]) -> float:
    return sum(_haversine(a, b) for a, b in zip(route, route[1:]))


if __name__ == "__main__":
    from .osm_source import load_segments

    segs = load_segments()
    rng = random.Random(42)
    print(f"已加载 {len(segs)} 条 segment")
    print("=== 单段截取（5km） ===")
    for _ in range(3):
        r, sid = random_slice(segs, rng, 5000.0)
        print(f"  segment {sid}: {len(r)} 点, 实测 {route_length_m(r) / 1000:.1f} km")
    print("=== 两段拼接（每段 3km） ===")
    for _ in range(3):
        r, ids = chained_route(segs, rng, n_legs=2, leg_m=3000.0)
        print(f"  segments {ids}: {len(r)} 点, 实测 {route_length_m(r) / 1000:.1f} km, 首尾 {r[0]} -> {r[-1]}")
