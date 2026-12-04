"""异步压测引擎：预热 + 固定窗口测量 + 延迟分位数与错误统计。

设计要点：
  - 每 worker 独立 RNG（可复现），请求由场景工厂生成；
  - 预热期不计入统计（连接池、索引缓存升温）；
  - 指标：QPS、P50/P95/P99、错误数与错误分类；
  - 饱和判据：P99 > 500ms 或错误率 > 1%（报告标注）。
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

RequestFactory = Callable[[random.Random], Awaitable[tuple[str, object]]]
#: 返回 (method_path, json_body) 或 (method_path, None) 表示 GET


@dataclass(slots=True)
class LoadResult:
    name: str
    requests: int = 0
    errors: int = 0
    error_kinds: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    duration_s: float = 0.0
    latencies_ms: list[float] = field(default_factory=lambda: list[float]())

    @property
    def qps(self) -> float:
        return self.requests / self.duration_s if self.duration_s > 0 else 0.0

    @property
    def error_rate(self) -> float:
        return self.errors / self.requests if self.requests > 0 else 0.0

    def summary(self) -> dict[str, object]:
        lat = sorted(self.latencies_ms) if self.latencies_ms else [0.0]

        def pct(p: float) -> float:
            idx = min(int(len(lat) * p), len(lat) - 1)
            return round(lat[idx], 1)

        return {
            "name": self.name,
            "requests": self.requests,
            "qps": round(self.qps, 1),
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
            "errors": self.errors,
            "error_rate": round(self.error_rate, 4),
            "saturated": self.p99_sat or self.err_sat,
            **({"error_kinds": self.error_kinds} if self.error_kinds else {}),
        }

    @property
    def p99_sat(self) -> bool:
        return bool(self.latencies_ms) and sorted(self.latencies_ms)[min(int(len(self.latencies_ms) * 0.99), len(self.latencies_ms) - 1)] > 500

    @property
    def err_sat(self) -> bool:
        return self.error_rate > 0.01


class LoadRunner:
    def __init__(
        self,
        base_url: str,
        concurrency: int,
        duration_s: float,
        warmup_s: float = 10.0,
        timeout_s: float = 30.0,
    ) -> None:
        self._base_url = base_url
        self._concurrency = concurrency
        self._duration_s = duration_s
        self._warmup_s = warmup_s
        self._timeout_s = timeout_s

    async def run(self, name: str, factory: RequestFactory, seed: int = 7) -> LoadResult:
        result = LoadResult(name=name)
        stop = asyncio.Event()
        started = time.monotonic()

        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_s,
            limits=httpx.Limits(max_connections=self._concurrency * 2),
        ) as client:

            async def worker(worker_id: int) -> None:
                rng = random.Random(seed * 1009 + worker_id)
                while not stop.is_set():
                    path, body = await factory(rng)
                    t0 = time.monotonic()
                    try:
                        if body is None:
                            r = await client.get(path)
                        else:
                            r = await client.post(path, json=body)
                        elapsed = (time.monotonic() - t0) * 1000.0
                        if time.monotonic() - started >= self._warmup_s:
                            result.requests += 1
                            result.latencies_ms.append(elapsed)
                            if r.status_code >= 400:
                                result.errors += 1
                                kind = f"HTTP{r.status_code}"
                                result.error_kinds[kind] = result.error_kinds.get(kind, 0) + 1
                    except Exception as exc:
                        if time.monotonic() - started >= self._warmup_s:
                            result.requests += 1
                            result.errors += 1
                            kind = type(exc).__name__
                            result.error_kinds[kind] = result.error_kinds.get(kind, 0) + 1

            tasks = [asyncio.create_task(worker(i)) for i in range(self._concurrency)]
            await asyncio.sleep(self._duration_s + self._warmup_s)
            stop.set()
            await asyncio.gather(*tasks)

        result.duration_s = round(time.monotonic() - started - self._warmup_s, 2)
        return result
