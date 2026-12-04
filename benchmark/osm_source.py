"""OSM 数据源：从本地 osm 库抽取点位池与道路 segment（压测数据地基）。

数据来源：osm2pgsql 导入的中国区 PBF（public.planet_osm_point / planet_osm_line，
Web Mercator 3857 坐标）。输出统一转为 4326，落盘 benchmark/data/ 下的 CSV，
供事件灌库与路线生成复用（数据文件不入库，脚本可重现）。

segment 语义：一条 OSM way（planet_osm_line 一行）即一个 segment，
segment_id 取 osm_id，点串为其折线坐标序列——压测中线性事件的
road_segment_id 与路线召回的 segment 输入均以此为准。
"""

import csv
from dataclasses import dataclass
from pathlib import Path

import psycopg

DSN = "postgresql://localhost:5432/osm"

#: 北京五环矩形（lng_min, lat_min, lng_max, lat_max）
BEIJING_BBOX = (116.25, 39.83, 116.55, 40.05)

#: 压测采用的干道等级
ROAD_CLASSES = (
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "residential",
    "unclassified",
)

Point = tuple[float, float]  # (lng, lat)

DATA_DIR = Path(__file__).parent / "data"
POINTS_CSV = DATA_DIR / "points.csv"
SEGMENTS_CSV = DATA_DIR / "segments.csv"


@dataclass(frozen=True, slots=True)
class Segment:
    """道路 segment：osm way 的折线（压测中的路线与线性事件地基）。"""

    segment_id: int
    highway: str
    points: list[Point]
    length_m: float


def parse_linestring(wkt: str) -> list[Point]:
    """解析 'LINESTRING(x y, x y, ...)' 为 (lng, lat) 点串。"""
    body = wkt[wkt.find("(") + 1 : wkt.rfind(")")]
    out: list[Point] = []
    for pair in body.split(","):
        parts = pair.strip().split(" ")
        out.append((float(parts[0]), float(parts[1])))
    return out


def extract_points(
    dsn: str = DSN,
    bbox: tuple[float, float, float, float] = BEIJING_BBOX,
    limit: int = 120_000,
) -> list[Point]:
    """抽取点位池（planet_osm_point，随机采样）。"""
    params: dict[str, object] = {
        "x0": bbox[0], "y0": bbox[1], "x1": bbox[2], "y1": bbox[3], "limit": limit,
    }
    sql = """
        SELECT ST_X(p), ST_Y(p) FROM (
            SELECT ST_Transform(way, 4326) AS p
            FROM public.planet_osm_point
            WHERE way && ST_Transform(
                ST_MakeEnvelope(%(x0)s, %(y0)s, %(x1)s, %(y1)s, 4326), 3857)
            ORDER BY random()
            LIMIT %(limit)s
        ) t
    """
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [(float(r[0]), float(r[1])) for r in rows]


def extract_segments(
    dsn: str = DSN,
    bbox: tuple[float, float, float, float] = BEIJING_BBOX,
    min_len_m: float = 500.0,
) -> list[Segment]:
    """抽取道路 segment（干道等级，含点串与弧长）。"""
    from event_platform.domain.geometry import GeoPoint
    from event_platform.domain.scoring import haversine_m

    params: dict[str, object] = {
        "x0": bbox[0], "y0": bbox[1], "x1": bbox[2], "y1": bbox[3],
        "classes": list(ROAD_CLASSES), "min_len": min_len_m,
    }
    sql = """
        SELECT osm_id, highway, ST_AsText(ST_Transform(way, 4326)) AS wkt,
               ST_Length(way) AS len_m
        FROM public.planet_osm_line
        WHERE highway = ANY(%(classes)s)
          AND way && ST_Transform(
              ST_MakeEnvelope(%(x0)s, %(y0)s, %(x1)s, %(y1)s, 4326), 3857)
          AND ST_Length(way) >= %(min_len)s
        ORDER BY osm_id
    """
    out: list[Segment] = []
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(sql, params).fetchall()
    for r in rows:
        points = parse_linestring(str(r[2]))
        if not points:
            continue
        # 应用侧复核弧长（4326 球面），与库内 3857 平面长度略有差异属预期
        sphere_len = sum(
            haversine_m(GeoPoint(lng=a[0], lat=a[1]), GeoPoint(lng=b[0], lat=b[1]))
            for a, b in zip(points, points[1:])
        )
        out.append(
            Segment(
                segment_id=int(r[0]), highway=str(r[1]),
                points=points, length_m=sphere_len,
            )
        )
    return out


# ------------------------------------------------------------------
# 落盘与加载（CSV，可重现）
# ------------------------------------------------------------------


def save_points(points: list[Point], path: Path = POINTS_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["lng", "lat"])
        writer.writerows(points)


def load_points(path: Path = POINTS_CSV) -> list[Point]:
    with path.open(encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader)  # header
        return [(float(r[0]), float(r[1])) for r in reader]


def save_segments(segments: list[Segment], path: Path = SEGMENTS_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["segment_id", "highway", "length_m", "wkt"])
        for s in segments:
            wkt = "LINESTRING(" + ", ".join(f"{p[0]} {p[1]}" for p in s.points) + ")"
            writer.writerow([s.segment_id, s.highway, round(s.length_m, 1), wkt])


def load_segments(path: Path = SEGMENTS_CSV) -> list[Segment]:
    with path.open(encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader)  # header
        return [
            Segment(
                segment_id=int(r[0]),
                highway=r[1],
                points=parse_linestring(r[3]),
                length_m=float(r[2]),
            )
            for r in reader
        ]


def prepare_all(dsn: str = DSN, point_limit: int = 120_000) -> tuple[list[Point], list[Segment]]:
    """抽取点位池与道路网并落盘。"""
    points = extract_points(dsn, limit=point_limit)
    save_points(points)
    segments = extract_segments(dsn)
    save_segments(segments)
    return points, segments


if __name__ == "__main__":
    pts, segs = prepare_all()
    total_km = sum(s.length_m for s in segs) / 1000
    print(f"点位池: {len(pts)} 点 -> {POINTS_CSV}")
    print(f"道路 segment: {len(segs)} 条 / 总长 {total_km:.0f} km -> {SEGMENTS_CSV}")
    by_class: dict[str, int] = {}
    for s in segs:
        by_class[s.highway] = by_class.get(s.highway, 0) + 1
    print("等级分布:", dict(sorted(by_class.items(), key=lambda kv: -kv[1])))
