"""基础设施：H3 计算的 h3-py 实现（官方 Python 绑定）。

cell 以 int（bigint）形态流转，与数据库列类型对齐；
h3-py v4 的 API 以十六进制字符串表示 cell，此处统一转换。
"""

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

import h3

from ..domain.geometry import GeoPoint


class H3PyProvider:
    def cell(self, lng: float, lat: float, resolution: int) -> int:
        return int(h3.latlng_to_cell(lat, lng, resolution), 16)

    def disk(self, cell: int, k: int) -> list[int]:
        return [int(c, 16) for c in h3.grid_disk(f"{cell:x}", k)]

    def parent(self, cell: int, resolution: int) -> int:
        return int(h3.cell_to_parent(f"{cell:x}", resolution), 16)

    def cell_center(self, cell: int) -> GeoPoint:
        lat, lng = h3.cell_to_latlng(f"{cell:x}")
        return GeoPoint(lng=lng, lat=lat)
