"""配套实验，按第十一章从仓库根目录运行。全程只读，无需数据库。"""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import h3

from event_platform.application.query_events import RouteRecallUseCase, discretize
from event_platform.application.query_tiles import _cell_to_ring
from event_platform.application.report_event import ReportEventCommand, ReportEventUseCase
from event_platform.application.submit_verdict import SubmitVerdictCommand, SubmitVerdictUseCase
from event_platform.domain.event import EventSource, GeoPoint
from event_platform.domain.scoring import distance_weight, haversine_m
from event_platform.domain.verdict import VerdictKind
from event_platform.infrastructure.h3_provider import H3PyProvider
from tests.test_domain import T0, make_event


class Clock:
    def now(self):
        return T0


async def spatial():
    provider = H3PyProvider()
    line = [GeoPoint(0, 0), GeoPoint(0.01, 0)]
    origin = provider.cell(0, 0, 9)
    disk = provider.disk(origin, 1)
    assert provider.cell(0.002, 0, 9) in disk
    assert provider.cell(0.003, 0, 9) not in disk
    cell = provider.cell(0.0002, 0, 9)
    parent = provider.parent(cell, 8)
    direct = provider.cell(0.0002, 0, 8)
    ring = _cell_to_ring(f"{parent:x}")
    assert parent != direct and ring and ring[0] != ring[-1]
    print("H3", h3.__version__, f"{origin:x}", len(disk))
    print("parent, direct, vertices", f"{parent:x}", f"{direct:x}", len(ring))

    # 仓储替身只记录调用参数。用例仍执行插值、双层扩圈、去重和排序。
    repo, catalog = AsyncMock(), AsyncMock()
    catalog.ttl_for.return_value = timedelta(minutes=30)
    a = make_event(id=1, score=0.5)
    b = make_event(id=2, score=2.5)
    repo.route_recall_by_segments.return_value = [(a, 0.0)]
    repo.route_recall.return_value = [(a, 10.0), (b, 110.57)]
    recall = RouteRecallUseCase(repo, catalog, Clock(), provider)
    await recall.execute(["S"], None, 3000)
    repo.route_recall.assert_not_awaited()
    views = await recall.execute(["S"], line, 3000)
    c9, c8, wkt, radius = repo.route_recall.await_args.args
    print("line", round(haversine_m(*line), 3), len(discretize(line)), len(c9), len(c8))
    assert (len(discretize(line)), len(c9), len(c8)) == (6, 19, 13)
    assert radius == 3000 and wkt.count(",") == 1
    for lat in (0.001, 0.003, 0.020):
        hit = [provider.cell(0.005, lat, r) in cells for r, cells in [(9, c9), (8, c8)]]
        distance = haversine_m(GeoPoint(0.005, lat), GeoPoint(0.005, 0))
        print("candidate", lat, *hit, round(distance, 3))
        assert distance < radius
        assert hit == [lat < 0.020] * 2
    # 经度始终落在赤道短弧内。球面上最近位置是同经度的赤道点。
    rows = []
    c9, c8 = set(c9), set(c8)
    for i in range(11):
        lng = i / 1000
        for j in range(-60, 61):
            lat = j / 2000
            metres = haversine_m(GeoPoint(lng, lat), GeoPoint(lng, 0))
            ninth = provider.cell(lng, lat, 9) in c9
            eighth = provider.cell(lng, lat, 8) in c8
            rows.append((metres, ninth, eighth))
    reference = {
        200: (77, 77, 77, 77),
        500: (187, 164, 187, 187),
        1000: (385, 165, 382, 382),
        2000: (781, 165, 495, 495),
        3000: (1177, 165, 495, 495),
    }
    for radius in reference:
        inside = [(a, b) for d, a, b in rows if d <= radius]
        counts = (len(inside), sum(a for a, b in inside),
                  sum(b for a, b in inside), sum(a or b for a, b in inside))
        assert counts == reference[radius]
        print("transect", radius, *counts)

    order = [(v.event.id, v.on_route, v.distance_m) for v in views]
    print("mock rows", order)
    assert order == [(1, True, 0.0), (2, False, 110.6)]


def construction():
    """同一次补报之后，比较确认票对三次否认的影响。"""
    ttl = timedelta(days=7)
    start = T0 + timedelta(minutes=2)
    event = make_event(type_code="CONSTRUCTION", created_at=start,
                       expire_at=T0 + ttl, road_segment_id="S")
    event.merge_report(EventSource.USER, ttl, T0 + timedelta(minutes=8))
    assert event.expire_at == start + ttl
    assert (event.report_count, event.confirm_count, event.score) == (1, 0, 1)
    confirmed = replace(event)
    confirmed.apply_verdict(VerdictKind.CONFIRM, 1, ttl, T0 + timedelta(minutes=12))
    assert confirmed.expire_at == start + ttl
    for i in range(3):
        when = T0 + timedelta(days=1, minutes=i)
        for row in (event, confirmed):
            row.apply_verdict(VerdictKind.DENY, 1, ttl, when)
    assert (event.status.value, event.score) == ("REJECTED", -2)
    assert (confirmed.status.value, confirmed.score) == ("ACTIVE", -1)
    confirmed.withdraw()
    assert confirmed.status.value == "RESOLVED"
    print("construction", event.status.value, confirmed.status.value)


def temporal():
    ttl = timedelta(minutes=30)
    event = make_event(type_code="JAM", created_at=T0 + timedelta(minutes=2),
                       expire_at=T0 + ttl)
    event.merge_report(EventSource.USER, ttl, T0 + timedelta(minutes=8))
    assert event.expire_at == T0 + timedelta(minutes=38)
    before = replace(event)
    event.apply_verdict(VerdictKind.CONFIRM, 1.0, ttl, T0 + timedelta(minutes=12))
    assert event.score == 2 and event.confirm_count == 1 and event.report_count == 1
    assert event.expire_at == T0 + timedelta(minutes=42)
    assert event.is_expired(T0 + timedelta(minutes=42))
    assert not event.needs_verification(ttl, T0 + timedelta(minutes=12))
    print("renewal", event.score, event.expire_at.isoformat())
    before.apply_verdict(VerdictKind.CONFIRM, 0, ttl, T0 + timedelta(minutes=12))
    for i in range(3):
        before.apply_verdict(VerdictKind.DENY, 1, ttl, T0 + timedelta(minutes=13+i))
    print("zero weight", before.status.value, before.score, before.deny_count)
    assert before.status.value == "ACTIVE" and before.score == -2
    assert [distance_weight(d) for d in (499, 500, 1999, 2000)] == [1, 0.5, 0.5, 0.2]


async def writes():
    # 记录用例交给仓储的对象，显式安排两次读取得到同一旧版本。
    repo, catalog = AsyncMock(), AsyncMock()
    catalog.ttl_for.return_value = timedelta(minutes=30)
    repo.find_merge_candidate.return_value = None
    repo.insert_event.return_value = 1
    report = ReportEventUseCase(repo, catalog, H3PyProvider(), Clock())
    first = ReportEventCommand("JAM", 0, 0, uid=101, road_segment_id="S")
    result = await report.execute(first)
    initial, payload = repo.insert_event.await_args.args
    assert not result.merged and "road_segment_id" not in payload
    initial.id = result.event_id
    repo.find_merge_candidate.return_value = replace(initial)
    second = replace(first, uid=102, lng=0.002, road_segment_id="T")
    result = await report.execute(second)
    merged, payload = repo.save_merge.await_args.args
    assert result.merged and merged.road_segment_id == "S" and merged.report_count == 1
    assert initial.h3_res9 in repo.find_merge_candidate.await_args.args[0]
    assert "road_segment_id" not in payload and merged.score == 1.0
    print("merge", merged.road_segment_id, merged.report_count, merged.score)

    vote = SubmitVerdictUseCase(repo, catalog, Clock())
    for stale in (False, True):
        row = replace(initial)
        for uid in (103, 104):
            repo.get.return_value = replace(initial if stale else row)
            await vote.execute(SubmitVerdictCommand(1, uid, VerdictKind.CONFIRM, 0, 0))
            verdict, row = repo.save_verdict.await_args.args
            assert verdict.weight == 1 and verdict.uid == uid
        print("stale" if stale else "serial", row.confirm_count, row.score)
        assert (row.confirm_count, row.score) == ((1, 1.5) if stale else (2, 2.5))


def historical():
    path = Path("benchmark/results/results-20261202-185136.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    print("archive", data["concurrency"], data["warmup_s"], data["duration_s"])
    for row in data["results"]:
        if row["name"].startswith("A/tile-"):
            print(*(row[k] for k in ("name", "requests", "p50_ms", "p95_ms", "errors")))


if __name__ == "__main__":
    construction()
    temporal()
    asyncio.run(spatial())
    asyncio.run(writes())
    historical()
