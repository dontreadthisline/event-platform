"""BackgroundTasks 生命周期与容错测试（依赖注入假实现）。"""

import asyncio

from event_platform.infrastructure.background import BackgroundTasks


class FakeSweep:
    """TTL 扫描替身：首次返回一条过期记录，之后为空。"""

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self) -> list[int]:
        self.calls += 1
        return [42] if self.calls == 1 else []


class FakeDrain:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def __call__(self) -> int:
        self.calls += 1
        if self.fail:
            raise RuntimeError("drain boom")
        return 0


class TestBackgroundTasks:
    async def test_sweep_executes_and_stops_cleanly(self) -> None:
        sweep = FakeSweep()
        drain = FakeDrain()
        bg = BackgroundTasks(
            sweep_expired=sweep,  # type: ignore[arg-type]
            drain=drain,
            sweep_interval_s=0.01,
            outbox_interval_s=0.01,
        )
        bg.start()
        await asyncio.sleep(0.05)
        await bg.stop()
        assert sweep.calls >= 1
        assert drain.calls >= 1

    async def test_drain_error_does_not_kill_loop(self) -> None:
        sweep = FakeSweep()
        drain = FakeDrain(fail=True)
        bg = BackgroundTasks(
            sweep_expired=sweep,  # type: ignore[arg-type]
            drain=drain,
            sweep_interval_s=0.01,
            outbox_interval_s=0.01,
        )
        bg.start()
        await asyncio.sleep(0.05)
        await bg.stop()  # 循环吞异常继续运行，stop 优雅取消
        assert drain.calls >= 2

    async def test_stop_is_idempotent(self) -> None:
        bg = BackgroundTasks(
            sweep_expired=FakeSweep(),  # type: ignore[arg-type]
            drain=FakeDrain(),
            sweep_interval_s=1.0,
            outbox_interval_s=1.0,
        )
        bg.start()
        await bg.stop()
        await bg.stop()  # 二次停止不抛错
