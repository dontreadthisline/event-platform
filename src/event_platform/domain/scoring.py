"""众验计分：距离权重、球面距离、时间衰减（纯函数，文档 2.3）。"""

import math

from .event import GeoPoint

_EARTH_RADIUS_M = 6_371_008.8


def haversine_m(a: GeoPoint, b: GeoPoint) -> float:
    """两点球面距离（米）。"""
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = lat2 - lat1
    dlng = math.radians(b.lng - a.lng)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(h))


def distance_weight(dist_m: float) -> float:
    """验证位置权重（文档 2.3 示例值）。"""
    if dist_m < 500.0:
        return 1.0
    if dist_m < 2000.0:
        return 0.5
    return 0.2


def initial_score(base_confidence: float, merge_reports: int = 0) -> float:
    """初始计分 = 来源基础置信度（+ 并入上报叠加，由聚合行为维护）。"""
    return base_confidence
