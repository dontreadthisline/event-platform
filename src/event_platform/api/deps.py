"""接口层：依赖装配（Clean Arch 的组合根）。

领域层（纯 Python）← 应用层（用例编排）← 基础设施（PG 实现）在此完成接线；
路由通过 FastAPI 依赖拿到各用例，全部以 Protocol 类型面向用例。
"""

from dataclasses import dataclass
from typing import cast

from ..application.query_events import RouteRecallUseCase
from ..application.query_tiles import TileQueryUseCase
from ..application.report_event import ReportEventUseCase
from ..application.submit_verdict import SubmitVerdictUseCase, WithdrawEventUseCase
from ..application.ttl_sweep import SweepExpiredEventsUseCase
from ..config import Settings
from ..domain.ports import Clock, EventRepository, EventTypeCatalog, H3Provider
from ..domain.verdict import MergePolicy
from ..infrastructure.db import Pool, SystemClock
from ..infrastructure.h3_provider import H3PyProvider
from ..infrastructure.pg_repositories import PgEventRepository, PgEventTypeCatalog


@dataclass
class Container:
    settings: Settings
    pool: Pool
    repo: EventRepository
    catalog: EventTypeCatalog
    h3: H3Provider
    clock: Clock
    report_events: ReportEventUseCase
    submit_verdict: SubmitVerdictUseCase
    withdraw_event: WithdrawEventUseCase
    route_recall: RouteRecallUseCase
    query_tile: TileQueryUseCase
    sweep_expired: SweepExpiredEventsUseCase


def build_container(settings: Settings, pool: Pool) -> Container:
    repo = PgEventRepository(pool)
    catalog: EventTypeCatalog = PgEventTypeCatalog(pool)
    h3: H3Provider = H3PyProvider()
    clock: Clock = SystemClock()
    return Container(
        settings=settings,
        pool=pool,
        repo=cast(EventRepository, repo),
        catalog=catalog,
        h3=h3,
        clock=clock,
        report_events=ReportEventUseCase(repo, catalog, h3, clock, MergePolicy()),
        submit_verdict=SubmitVerdictUseCase(repo, catalog, clock),
        withdraw_event=WithdrawEventUseCase(repo),
        route_recall=RouteRecallUseCase(repo, catalog, clock, h3),
        query_tile=TileQueryUseCase(repo, catalog, clock, h3),
        sweep_expired=SweepExpiredEventsUseCase(repo, clock),
    )
