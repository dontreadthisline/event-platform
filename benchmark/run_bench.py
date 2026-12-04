"""压测编排：起服务 → 灌档 → 跑矩阵 → 结果落盘。

用法：
  uv run python -m benchmark.run_bench --smoke          # 管线验证（2 场景 × 10s）
  uv run python -m benchmark.run_bench --tiers A,B,C    # 全量（每场景 45s + 8s 预热）
  uv run python -m benchmark.run_bench --tiers A --duration 20

环境边界（报告需声明）：单机 PG17 + uvicorn + psycopg 池上限 10；
结论定位为原型瓶颈识别与档位间相对比较，非生产容量数字。
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .runner import LoadRunner
from .scenarios import ScenarioBuilder
from .seed import BENCH_DSN, TIERS, seed_tier

PORT = 8310
BASE = f"http://127.0.0.1:{PORT}"
RESULTS_DIR = Path(__file__).parent / "results"
CONCURRENCY = 200
WARMUP_S = 8.0

#: 场景矩阵：(结果名, ScenarioBuilder 方法, 参数)
FULL_MATRIX: list[tuple[str, str, dict[str, object]]] = [
    ("report-uniform", "report_uniform", {}),
    ("report-hotspot", "report_hotspot", {}),
    ("report-mined", "report_mined", {}),
    ("verdict-spread", "verdict_spread", {}),
    ("verdict-hot-event", "verdict_hot_event", {"hot_event_id": 1}),
    ("route-segment", "route_segment", {}),
    ("detail", "detail", {}),
    ("route-2k", "route_recall", {"routes_key": "2k"}),
    ("route-10k", "route_recall", {"routes_key": "10k"}),
    ("route-30k", "route_recall", {"routes_key": "30k"}),
    ("tile-z8", "tile", {"z": 8}),
    ("tile-z11", "tile", {"z": 11}),
    ("tile-z14", "tile", {"z": 14}),
    ("mixed-73", "mixed", {}),
]

#: C 档核心子集（LOD 稳定性与超容量行为验证）
C_SUBSET = {"report-hotspot", "route-segment", "route-10k", "tile-z8", "tile-z14", "mixed-73"}

#: 4-worker 对比轮的场景
WORKERS_PROBE = {"report-hotspot", "mixed-73"}


def start_server(workers: int = 1) -> subprocess.Popen[bytes]:
    # 池上限随 worker 数分摊：4 worker × 20 = 80 < PG max_connections(100)
    pool_max = 50 if workers == 1 else 20
    env = os.environ | {
        "EVT_DATABASE_URL": BENCH_DSN,
        "EVT_DB_POOL_MAX": str(pool_max),
        "EVT_SWEEP_INTERVAL_S": "60",
        "EVT_OUTBOX_INTERVAL_S": "60",
    }
    log = open(RESULTS_DIR / "server.log", "ab")  # noqa: SIM115
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "event_platform.api.main:app",
            "--port", str(PORT), "--workers", str(workers), "--log-level", "warning",
        ],
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    for _ in range(120):
        try:
            r = httpx.get(f"{BASE}/healthz", timeout=1.0)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("server did not become healthy within 60s")


def stop_server(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_matrix(
    builder: ScenarioBuilder,
    tier_name: str,
    matrix: list[tuple[str, str, dict[str, object]]],
    duration_s: float,
    prefix: str = "",
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for name, method, kwargs in matrix:
        factory = getattr(builder, method)(**kwargs)
        runner = LoadRunner(BASE, concurrency=CONCURRENCY, duration_s=duration_s, warmup_s=WARMUP_S)
        result = asyncio.run(runner.run(f"{prefix}{tier_name}/{name}", factory))
        summary = result.summary()
        print(f"  {summary['name']:<28} qps={summary['qps']:>8} p50={summary['p50_ms']:>6}ms "
              f"p95={summary['p95_ms']:>6}ms p99={summary['p99_ms']:>6}ms err={summary['error_rate']}")
        out.append(summary)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tiers", default="A,B,C")
    parser.add_argument("--duration", type=float, default=45.0)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--workers-probe", action="store_true", default=True)
    parser.add_argument("--scenarios", default="", help="逗号分隔的场景名过滤（复测指定场景）")
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    tiers = args.tiers.split(",")
    duration = 10.0 if args.smoke else args.duration
    scenario_filter = set(args.scenarios.split(",")) if args.scenarios else None

    all_results: list[dict[str, object]] = []

    proc = start_server(workers=1)
    try:
        for tier_name in tiers:
            tier = TIERS[tier_name]
            print(f"\n===== Tier {tier_name}（活跃 {tier.active:,} / 终态 {tier.terminal:,}） =====")
            seed_tier(tier)
            builder = ScenarioBuilder(tier.active)
            if args.smoke:
                matrix = [m for m in FULL_MATRIX if m[0] in ("report-hotspot", "route-segment")]
            elif scenario_filter is not None:
                matrix = [m for m in FULL_MATRIX if m[0] in scenario_filter]
            elif tier_name == "C":
                matrix = [m for m in FULL_MATRIX if m[0] in C_SUBSET]
            else:
                matrix = FULL_MATRIX
            all_results.extend(run_matrix(builder, tier_name, matrix, duration))
    finally:
        stop_server(proc)

    # 4-worker 对比（B 档数据；池随 worker 数分摊，避免超过 PG max_connections）
    if args.workers_probe and not args.smoke and "B" in tiers:
        print("\n===== 4-worker 对比（Tier B） =====")
        seed_tier(TIERS["B"])
        builder = ScenarioBuilder(TIERS["B"].active)
        proc4 = start_server(workers=4)
        try:
            matrix = [m for m in FULL_MATRIX if m[0] in WORKERS_PROBE]
            if scenario_filter is not None:
                matrix = [m for m in FULL_MATRIX if m[0] in scenario_filter]
            all_results.extend(run_matrix(builder, "B(4w)", matrix, duration))
        finally:
            stop_server(proc4)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = RESULTS_DIR / f"results-{stamp}.json"
    payload = {
        "timestamp": stamp,
        "concurrency": CONCURRENCY,
        "duration_s": duration,
        "warmup_s": WARMUP_S,
        "results": all_results,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")


if __name__ == "__main__":
    main()
