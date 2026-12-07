"""基础设施：PostgreSQL 仓储实现（事件聚合 + 类型字典 + outbox 消费）。

事务边界收敛在仓储内部；应用层不感知连接与 SQL。
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from psycopg.errors import UniqueViolation
from psycopg.types.json import Json
from ..domain.event import Event, EventSource, EventStatus, GeoPoint
from ..domain.exceptions import InvalidTransition, VerdictConflict
from ..domain.ports import TileAggRow
from ..domain.verdict import Verdict
from .db import Pool, Row

logger = logging.getLogger(__name__)

_EVENT_COLS = """
    id, type_code, source, status,
    ST_X(geom::geometry) AS lng, ST_Y(geom::geometry) AS lat,
    h3_res9, h3_res8, road_segment_id, direction,
    occurred_at, created_at, expire_at, last_confirmed_at,
    score, report_count, confirm_count, deny_count, reporter_uid,
    metadata, evidence
"""


def _j(v: dict[str, object] | None) -> Json | None:
    return Json(v) if v is not None else None


def _row_to_event(row: Row) -> Event:
    return Event(
        id=int(row["id"]),
        type_code=str(row["type_code"]),
        source=EventSource(str(row["source"])),
        status=EventStatus(str(row["status"])),
        location=GeoPoint(lng=float(row["lng"]), lat=float(row["lat"])),
        h3_res9=int(row["h3_res9"]),
        h3_res8=int(row["h3_res8"]),
        occurred_at=row["occurred_at"],
        created_at=row["created_at"],
        expire_at=row["expire_at"],
        last_confirmed_at=row["last_confirmed_at"],
        score=float(row["score"]),
        report_count=int(row["report_count"]),
        confirm_count=int(row["confirm_count"]),
        deny_count=int(row["deny_count"]),
        reporter_uid=row["reporter_uid"],
        road_segment_id=row["road_segment_id"],
        direction=row["direction"],
        metadata=row["metadata"],
        evidence=row["evidence"],
    )


class PgEventRepository:
    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def find_merge_candidate(
        self, cells: Sequence[int], type_code: str, occurred_at: datetime, window: timedelta
    ) -> Event | None:
        t0 = occurred_at - window
        t1 = occurred_at + window
        sql = f"""
            SELECT {_EVENT_COLS} FROM evt.event
            WHERE status = 'ACTIVE' AND type_code = %(type)s
              AND h3_res9 = ANY(%(cells)s)
              AND occurred_at BETWEEN %(t0)s AND %(t1)s
            ORDER BY created_at DESC
            LIMIT 1
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, {"type": type_code, "cells": list(cells), "t0": t0, "t1": t1})
            row = await cur.fetchone()
        return _row_to_event(row) if row is not None else None

    async def insert_event(self, event: Event, report_payload: dict[str, object]) -> int:
        sql_insert = """
            INSERT INTO evt.event (
                type_code, source, status, geom, h3_res9, h3_res8,
                road_segment_id, direction, occurred_at, created_at, expire_at,
                score, reporter_uid, metadata, evidence
            ) VALUES (
                %(type_code)s, %(source)s, %(status)s,
                ST_SetSRID(ST_MakePoint(%(lng)s::float8, %(lat)s::float8), 4326)::geography,
                %(h3_res9)s, %(h3_res8)s,
                %(road_segment_id)s, %(direction)s,
                %(occurred_at)s, %(created_at)s, %(expire_at)s,
                %(score)s, %(reporter_uid)s, %(metadata)s, %(evidence)s
            )
            RETURNING id
        """
        params: dict[str, object] = {
            "type_code": event.type_code,
            "source": event.source.value,
            "status": event.status.value,
            "lng": event.location.lng,
            "lat": event.location.lat,
            "h3_res9": event.h3_res9,
            "h3_res8": event.h3_res8,
            "road_segment_id": event.road_segment_id,
            "direction": event.direction,
            "occurred_at": event.occurred_at,
            "created_at": event.created_at,
            "expire_at": event.expire_at,
            "score": event.score,
            "reporter_uid": event.reporter_uid,
            "metadata": _j(event.metadata),
            "evidence": _j(event.evidence),
        }
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(sql_insert, params)
                row = await cur.fetchone()
                assert row is not None
                event_id = int(row["id"])
                await conn.execute(
                    "INSERT INTO evt.event_report (payload, result, target_event_id) "
                    "VALUES (%(p)s, 'NEW', %(id)s)",
                    {"p": Json(report_payload), "id": event_id},
                )
                await conn.execute(
                    "INSERT INTO evt.outbox (event_id, kind, payload) "
                    "VALUES (%(id)s, 'CREATED', %(p)s)",
                    {"id": event_id, "p": Json({"type_code": event.type_code, "source": event.source.value})},
                )
        return event_id

    async def save_merge(self, event: Event, report_payload: dict[str, object]) -> None:
        assert event.id is not None
        sql = """
            UPDATE evt.event
            SET report_count = %(report_count)s, score = %(score)s,
                expire_at = %(expire_at)s, last_confirmed_at = %(last_confirmed_at)s
            WHERE id = %(id)s AND status = 'ACTIVE'
            RETURNING id
        """
        params: dict[str, object] = {
            "report_count": event.report_count,
            "score": event.score,
            "expire_at": event.expire_at,
            "last_confirmed_at": event.last_confirmed_at,
            "id": event.id,
        }
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(sql, params)
                row = await cur.fetchone()
                if row is None:
                    raise InvalidTransition(event.id, "merge report", "non-ACTIVE")
                await conn.execute(
                    "INSERT INTO evt.event_report (payload, result, target_event_id) "
                    "VALUES (%(p)s, 'MERGED', %(id)s)",
                    {"p": Json(report_payload), "id": event.id},
                )
                await conn.execute(
                    "INSERT INTO evt.outbox (event_id, kind, payload) "
                    "VALUES (%(id)s, 'MERGED', %(p)s)",
                    {"id": event.id, "p": Json({"report_count": event.report_count, "score": event.score})},
                )

    async def get(self, event_id: int) -> Event | None:
        sql = f"SELECT {_EVENT_COLS} FROM evt.event WHERE id = %(id)s"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, {"id": event_id})
            row = await cur.fetchone()
        return _row_to_event(row) if row is not None else None

    async def save_verdict(self, verdict: Verdict, event: Event) -> None:
        assert event.id is not None
        sql_verdict = """
            INSERT INTO evt.event_verdict (event_id, uid, verdict, geom, weight, created_at)
            VALUES (%(event_id)s, %(uid)s, %(verdict)s,
                    ST_SetSRID(ST_MakePoint(%(lng)s::float8, %(lat)s::float8), 4326)::geography,
                    %(weight)s, %(created_at)s)
        """
        loc = verdict.location
        v_params: dict[str, object] = {
            "event_id": verdict.event_id,
            "uid": verdict.uid,
            "verdict": verdict.kind.value,
            "lng": loc.lng if loc is not None else None,
            "lat": loc.lat if loc is not None else None,
            "weight": verdict.weight,
            "created_at": verdict.created_at,
        }
        sql_update = """
            UPDATE evt.event
            SET score = %(score)s, confirm_count = %(confirm_count)s, deny_count = %(deny_count)s,
                expire_at = %(expire_at)s, last_confirmed_at = %(last_confirmed_at)s,
                status = %(status)s
            WHERE id = %(id)s
        """
        e_params: dict[str, object] = {
            "score": event.score,
            "confirm_count": event.confirm_count,
            "deny_count": event.deny_count,
            "expire_at": event.expire_at,
            "last_confirmed_at": event.last_confirmed_at,
            "status": event.status.value,
            "id": event.id,
        }
        outbox_payload: dict[str, object] = {
            "uid": verdict.uid,
            "verdict": verdict.kind.value,
            "weight": verdict.weight,
            "score": event.score,
            "status": event.status.value,
        }
        try:
            async with self._pool.connection() as conn:
                async with conn.transaction():
                    await conn.execute(sql_verdict, v_params)
                    await conn.execute(sql_update, e_params)
                    await conn.execute(
                        "INSERT INTO evt.outbox (event_id, kind, payload) "
                        "VALUES (%(id)s, 'VERDICT', %(p)s)",
                        {"id": event.id, "p": Json(outbox_payload)},
                    )
        except UniqueViolation as exc:
            raise VerdictConflict(str(exc)) from exc

    async def set_status(self, event_id: int, status: EventStatus) -> None:
        sql = """
            UPDATE evt.event SET status = %(status)s
            WHERE id = %(id)s AND status = 'ACTIVE'
            RETURNING id
        """
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(sql, {"status": status.value, "id": event_id})
                row = await cur.fetchone()
                if row is None:
                    raise InvalidTransition(event_id, "set status", "non-ACTIVE")
                await conn.execute(
                    "INSERT INTO evt.outbox (event_id, kind, payload) "
                    "VALUES (%(id)s, %(kind)s, %(p)s)",
                    {"id": event_id, "kind": status.value, "p": Json({"event_id": event_id})},
                )

    async def search_active(
        self,
        center: GeoPoint,
        radius_m: float,
        types: Sequence[str] | None = None,
        needs_verification_only: bool = False,
    ) -> list[tuple[Event, float]]:
        point = "ST_SetSRID(ST_MakePoint(%(lng)s::float8, %(lat)s::float8), 4326)::geography"
        sql = f"""
            SELECT {_EVENT_COLS},
                   ST_Distance(e.geom, {point}) AS dist_m
            FROM evt.event e
            WHERE e.status = 'ACTIVE' AND e.expire_at > now()
              AND ST_DWithin(e.geom, {point}, %(radius_m)s)
        """
        params: dict[str, object] = {"lng": center.lng, "lat": center.lat, "radius_m": radius_m}
        if types:
            sql += " AND e.type_code = ANY(%(types)s)"
            params["types"] = list(types)
        if needs_verification_only:
            sql += """
              AND (
                e.score < 2.0
                OR e.last_confirmed_at IS NULL
                OR e.last_confirmed_at < now() - 2 * (
                    SELECT default_ttl FROM evt.event_type WHERE code = e.type_code
                )
              )
            """
        sql += " ORDER BY dist_m LIMIT 100"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall()
        return [(_row_to_event(r), float(r["dist_m"])) for r in rows]

    async def route_recall(
        self,
        cells9: Sequence[int],
        cells8: Sequence[int],
        line_wkt: str,
        corridor_m: float,
    ) -> list[tuple[Event, float]]:
        sql = f"""
            SELECT {_EVENT_COLS},
                   ST_Distance(e.geom, ST_GeomFromText(%(wkt)s, 4326)::geography) AS dist_m
            FROM evt.event e
            WHERE e.status = 'ACTIVE' AND e.expire_at > now()
              AND (e.h3_res9 = ANY(%(cells9)s) OR e.h3_res8 = ANY(%(cells8)s))
              AND ST_DWithin(e.geom, ST_GeomFromText(%(wkt)s, 4326)::geography, %(corridor_m)s)
            ORDER BY dist_m
            LIMIT 200
        """
        params: dict[str, object] = {
            "cells9": list(cells9),
            "cells8": list(cells8),
            "wkt": line_wkt,
            "corridor_m": corridor_m,
        }
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall()
        return [(_row_to_event(r), float(r["dist_m"])) for r in rows]

    async def route_recall_by_segments(self, segment_ids: list[str]) -> list[tuple[Event, float]]:
        """segment 直连：整数 JOIN，事件挂路即命中（文档 3.4 segment 形态）。"""
        sql = f"""
            SELECT {_EVENT_COLS}, 0::float AS dist_m
            FROM evt.event e
            WHERE e.status = 'ACTIVE' AND e.expire_at > now()
              AND e.road_segment_id = ANY(%(segment_ids)s)
            ORDER BY e.score DESC
            LIMIT 200
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, {"segment_ids": segment_ids})
            rows = await cur.fetchall()
        return [(_row_to_event(r), float(r["dist_m"])) for r in rows]

    async def expire_due(self, now: datetime) -> list[int]:
        sql = """
            WITH expired AS (
                UPDATE evt.event SET status = 'EXPIRED'
                WHERE status = 'ACTIVE' AND expire_at <= %(now)s
                RETURNING id
            )
            INSERT INTO evt.outbox (event_id, kind, payload)
            SELECT id, 'EXPIRED', jsonb_build_object('event_id', id) FROM expired
            RETURNING event_id
        """
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(sql, {"now": now})
                rows = await cur.fetchall()
        return [int(r["event_id"]) for r in rows]

    async def tile_aggregate(self, z: int, x: int, y: int, resolution: int) -> list[TileAggRow]:
        """H3 cell id + 聚合计数（边界由应用层用 h3-py 计算）。"""
        sql = """
            WITH bounds AS (
                SELECT ST_TileEnvelope(%(z)s, %(x)s, %(y)s) AS e
            ),
            agg AS (
                SELECT h3_cell_to_parent(e.h3_res9::h3index, %(res)s::integer) AS cell,
                       e.type_code AS type_code,
                       count(*) AS cnt
                FROM evt.event e, bounds
                WHERE e.status = 'ACTIVE' AND e.expire_at > now()
                  AND e.geom::geometry && ST_Transform((SELECT e FROM bounds), 4326)
                GROUP BY 1, 2
            )
            SELECT
                cell::text AS cell,
                sum(cnt) AS total,
                jsonb_object_agg(type_code, cnt) AS types
            FROM agg
            GROUP BY cell
            ORDER BY total DESC
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, {"z": z, "x": x, "y": y, "res": resolution})
            rows = await cur.fetchall()
        return [
            TileAggRow(
                cell=str(r["cell"]),
                total=int(r["total"]),
                types={k: int(v) for k, v in r["types"].items()},
            )
            for r in rows
        ]

    async def tile_detail(self, z: int, x: int, y: int, limit: int = 500) -> list[Event]:
        """高层级瓦片：范围内活跃事件逐条返回（文档 3.5 明细分支）。"""
        sql = f"""
            SELECT {_EVENT_COLS}
            FROM evt.event e
            WHERE e.status = 'ACTIVE' AND e.expire_at > now()
              AND e.geom::geometry && ST_Transform(ST_TileEnvelope(%(z)s, %(x)s, %(y)s), 4326)
            ORDER BY e.score DESC
            LIMIT %(limit)s
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, {"z": z, "x": x, "y": y, "limit": limit})
            rows = await cur.fetchall()
        return [_row_to_event(r) for r in rows]


class PgEventTypeCatalog:
    """类型字典：启动时全量加载到内存（字典小且静态）。"""

    def __init__(self, pool: Pool) -> None:
        self._pool = pool
        self._ttls: dict[str, timedelta] = {}

    async def load(self) -> None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT code, default_ttl FROM evt.event_type")
            rows = await cur.fetchall()
        self._ttls = {str(r["code"]): r["default_ttl"] for r in rows}
        logger.info("loaded %d event types", len(self._ttls))

    async def ttl_for(self, type_code: str) -> timedelta | None:
        return self._ttls.get(type_code)


async def drain_outbox(pool: Pool, limit: int = 100) -> list[Row]:
    """Outbox 消费（原型以日志模拟广播与挖掘回流；生产换 PGMQ Worker）。"""
    sql = """
        UPDATE evt.outbox SET processed_at = now()
        WHERE id IN (
            SELECT id FROM evt.outbox WHERE processed_at IS NULL ORDER BY id LIMIT %(limit)s
        )
        RETURNING id, event_id, kind, payload
    """
    async with pool.connection() as conn:
        cur = await conn.execute(sql, {"limit": limit})
        rows = list(await cur.fetchall())
    for r in rows:
        logger.info("outbox: event=%s kind=%s payload=%s", r["event_id"], r["kind"], r["payload"])
    return rows
