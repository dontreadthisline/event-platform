"""事件聚合根：状态机、TTL 续期与裁决规则的唯一权威。"""

import enum
from dataclasses import dataclass
from datetime import datetime, timedelta

from .exceptions import InvalidTransition
from .geometry import GeoPoint
from .verdict import VerdictKind

__all__ = ["GeoPoint", "Event", "EventStatus", "EventSource"]

#: 来源基础置信度（文档 2.1）
BASE_CONFIDENCE: dict["EventSource", float] = {}


class EventStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"
    RESOLVED = "RESOLVED"
    MERGED = "MERGED"

    @property
    def is_terminal(self) -> bool:
        return self is not EventStatus.ACTIVE


class EventSource(str, enum.Enum):
    USER = "USER"
    MINED = "MINED"
    PARTNER = "PARTNER"

    @property
    def base_confidence(self) -> float:
        return BASE_CONFIDENCE[self]


BASE_CONFIDENCE.update(
    {
        EventSource.USER: 0.5,
        EventSource.MINED: 0.3,
        EventSource.PARTNER: 0.7,
    }
)

#: 裁决参数（文档 2.2，示例值，配置化）
DENY_CLOSE_THRESHOLD = 3
MAX_ALIVE = timedelta(days=7)
EXPOSE_THRESHOLD = 1.0
NEEDS_VERIFY_SCORE = 2.0


@dataclass(slots=True)
class Event:
    """交通事件聚合根。

    判重合并、众验计分、TTL 续期、状态迁移全部收敛为聚合行为；
    持久化细节（SQL）由基础设施层的 Repository 负责。
    """

    id: int | None
    type_code: str
    source: EventSource
    status: EventStatus
    location: GeoPoint
    h3_res9: int
    h3_res8: int
    occurred_at: datetime
    created_at: datetime
    expire_at: datetime
    last_confirmed_at: datetime | None
    score: float
    report_count: int
    confirm_count: int
    deny_count: int
    reporter_uid: int | None
    road_segment_id: str | None = None
    direction: int | None = None
    metadata: dict[str, object] | None = None
    evidence: dict[str, object] | None = None

    # ------------------------------------------------------------------
    # 领域行为
    # ------------------------------------------------------------------

    def apply_verdict(self, kind: VerdictKind, weight: float, ttl: timedelta, now: datetime) -> None:
        """对事件施加一条众验记录（CONFIRM 续期 / DENY 计票并判断关闭阈值）。"""
        if self.status is not EventStatus.ACTIVE:
            raise InvalidTransition(self.id or 0, "apply verdict", self.status.value)

        if kind is VerdictKind.CONFIRM:
            self.confirm_count += 1
            self.score += weight
            self.last_confirmed_at = now
            ceiling = self.created_at + MAX_ALIVE
            self.expire_at = min(now + ttl, ceiling)
        else:
            self.deny_count += 1
            self.score -= weight
            if self.deny_count >= DENY_CLOSE_THRESHOLD and self.confirm_count < 1:
                self.status = EventStatus.REJECTED

    def merge_report(self, source: EventSource, ttl: timedelta, now: datetime) -> None:
        """判重命中：并入一次上报——计分叠加、续期（文档 2.4）。"""
        if self.status is not EventStatus.ACTIVE:
            raise InvalidTransition(self.id or 0, "merge report", self.status.value)
        self.report_count += 1
        self.score += source.base_confidence
        self.last_confirmed_at = now
        ceiling = self.created_at + MAX_ALIVE
        self.expire_at = min(now + ttl, ceiling)

    def withdraw(self) -> None:
        """上报者撤回（ACTIVE → RESOLVED）。"""
        if self.status is not EventStatus.ACTIVE:
            raise InvalidTransition(self.id or 0, "withdraw", self.status.value)
        self.status = EventStatus.RESOLVED

    # ------------------------------------------------------------------
    # 派生属性
    # ------------------------------------------------------------------

    def initial_score(self) -> float:
        return self.source.base_confidence

    def is_weak_expose(self) -> bool:
        """MINED 低置信事件：低于透出阈值，走弱透出通道（文档 3.4）。"""
        return self.score < EXPOSE_THRESHOLD

    def needs_verification(self, ttl: timedelta, now: datetime) -> bool:
        """透出携带的待验证标记（文档 2.2 待验证判定）。"""
        if self.score < NEEDS_VERIFY_SCORE:
            return True
        if self.last_confirmed_at is None:
            return True
        return (now - self.last_confirmed_at) > 2 * ttl

    def is_expired(self, now: datetime) -> bool:
        return self.status is EventStatus.ACTIVE and self.expire_at <= now
