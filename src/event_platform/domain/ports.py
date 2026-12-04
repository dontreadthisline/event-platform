"""领域端口（Protocol）：下游依赖的抽象，方便测试注入假实现。

应用层只依赖本模块定义的协议；基础设施层提供 PostgreSQL 实现，
测试提供内存/固定值实现。Clean Architecture 的依赖倒转在此落地。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from .event import Event, EventStatus, GeoPoint
from .verdict import Verdict


@dataclass(frozen=True, slots=True)
class TileAggRow:
    """瓦片聚合分支的库内聚合结果行（传输对象）。"""

    cell: int
    type_code: str
    count: int


class EventRepository(Protocol):
    """事件聚合的持久化端口。事务边界在实现内部收敛。"""

    async def find_merge_candidate(
        self, cells: Sequence[int], type_code: str, occurred_at: datetime, window: timedelta
    ) -> Event | None:
        """在 ACTIVE 事件中按 H3 cell 集合 + 类型 + 时间窗查找判重候选。"""
        ...

    async def insert_event(self, event: Event, report_payload: dict[str, object]) -> int:
        """新建事件（事务：INSERT event + event_report + outbox），返回新 id。"""
        ...

    async def save_merge(self, event: Event, report_payload: dict[str, object]) -> None:
        """持久化判重并入后的聚合变更（事务：UPDATE event + event_report + outbox）。"""
        ...

    async def get(self, event_id: int) -> Event | None:
        ...

    async def save_verdict(self, verdict: Verdict, event: Event) -> None:
        """事务：INSERT verdict + UPDATE event + outbox。

        重复投票由 (event_id, uid) 唯一约束兜底，实现应抛出 VerdictConflict。
        """
        ...

    async def set_status(self, event_id: int, status: EventStatus) -> None:
        """状态迁移（事务：UPDATE + outbox），用于 withdraw / expire。"""
        ...

    async def search_active(
        self,
        center: GeoPoint,
        radius_m: float,
        types: Sequence[str] | None = None,
        needs_verification_only: bool = False,
    ) -> list[tuple[Event, float]]:
        """已废弃：点周边查询接口已移除，保留端口供内部诊断使用。"""
        ...

    async def route_recall(
        self,
        cells9: Sequence[int],
        cells8: Sequence[int],
        line_wkt: str,
        corridor_m: float,
    ) -> list[tuple[Event, float]]:
        """路线走廊召回：粗筛 cell 集合 + ST_DWithin 精筛，返回 (事件, 距路线米数)。"""
        ...

    async def route_recall_by_segments(self, segment_ids: list[str]) -> list[tuple[Event, float]]:
        """segment 直连召回：事件挂在路段上即命中（整数 JOIN，免几何计算）。"""
        ...

    async def expire_due(self, now: datetime) -> list[int]:
        """TTL 扫描：ACTIVE → EXPIRED，返回迁移的事件 id 列表（含 outbox）。"""
        ...

    async def tile_aggregate(self, z: int, x: int, y: int, resolution: int) -> list[TileAggRow]:
        """瓦片低层级分支：范围内活跃事件按 H3 父桶聚合（库内 group by）。"""
        ...

    async def tile_detail(self, z: int, x: int, y: int, limit: int = 500) -> list[Event]:
        """瓦片高层级分支：范围内活跃事件逐条返回。"""
        ...


class EventTypeCatalog(Protocol):
    """事件类型字典端口：TTL 与合法性校验。"""

    async def ttl_for(self, type_code: str) -> timedelta | None:
        ...


class H3Provider(Protocol):
    """H3 计算端口：应用侧计算 cell，避免 SQL 往返。"""

    def cell(self, lng: float, lat: float, resolution: int) -> int:
        ...

    def disk(self, cell: int, k: int) -> list[int]:
        ...

    def parent(self, cell: int, resolution: int) -> int:
        ...

    def cell_center(self, cell: int) -> GeoPoint:
        """桶中心坐标（lng, lat）。"""
        ...


class Clock(Protocol):
    """时钟端口：测试注入固定时间。"""

    def now(self) -> datetime:
        ...
