"""基础几何值对象。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GeoPoint:
    lng: float
    lat: float
