"""众验值对象与判重策略。"""

import enum
from dataclasses import dataclass
from datetime import datetime, timedelta

from .geometry import GeoPoint


class VerdictKind(str, enum.Enum):
    CONFIRM = "CONFIRM"
    DENY = "DENY"


@dataclass(frozen=True, slots=True)
class Verdict:
    """一条众验记录（值对象）：提交时位置参与距离权重。"""

    event_id: int
    uid: int
    kind: VerdictKind
    location: GeoPoint | None
    weight: float
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MergePolicy:
    """上报判重策略（文档 2.4）：H3 分辨率、k-ring 半径、时间窗。"""

    resolution: int = 9
    k_ring: int = 1
    window: timedelta = timedelta(minutes=10)
