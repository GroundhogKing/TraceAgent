"""One cooperative lifecycle per Agent run. Mutations belong to its asyncio loop."""

import asyncio
from enum import Enum, auto

from .event_bus import EventType, as_bus


class RunState(Enum):
    PENDING = "等待任务"
    RUNNING = "运行中"
    PAUSING = "正在暂停"
    PAUSED = "已暂停"
    COMPLETED = "已完成"
    HANDOFF = "待接续"
    CANCELLED = "已停止"
    FAILED = "运行失败"
    TIMED_OUT = "已超时"


class RunEvent(Enum):
    START = auto()
    PAUSE = auto()
    SUSPEND = auto()
    RESUME = auto()
    COMPLETE = auto()
    HANDOFF = auto()
    CANCEL = auto()
    FAIL = auto()
    TIMEOUT = auto()


TRANSITIONS = {
    (RunState.PENDING, RunEvent.START): RunState.RUNNING,
    (RunState.RUNNING, RunEvent.PAUSE): RunState.PAUSING,
    (RunState.PAUSING, RunEvent.SUSPEND): RunState.PAUSED,
    (RunState.PAUSING, RunEvent.RESUME): RunState.RUNNING,
    (RunState.PAUSED, RunEvent.RESUME): RunState.RUNNING,
    (RunState.RUNNING, RunEvent.HANDOFF): RunState.HANDOFF,
    (RunState.RUNNING, RunEvent.COMPLETE): RunState.COMPLETED,
}
for active in (RunState.RUNNING, RunState.PAUSING, RunState.PAUSED):
    TRANSITIONS[active, RunEvent.CANCEL] = RunState.CANCELLED
    TRANSITIONS[active, RunEvent.FAIL] = RunState.FAILED
    TRANSITIONS[active, RunEvent.TIMEOUT] = RunState.TIMED_OUT


class RunController:
    def __init__(self, timeout=120):
        self.state = RunState.PENDING
        self.handoff = False
        self.timeout = timeout
        self._loop = None

    def request(self, event):
        """Qt may post commands, but never touches the asyncio.Event."""
        loop = self._loop
        if loop is None or event not in (RunEvent.PAUSE, RunEvent.RESUME):
            return
        try:
            loop.call_soon_threadsafe(self.transition, event)
        except RuntimeError:
            if not loop.is_closed():
                raise

    def transition(self, event):
        target = TRANSITIONS.get((self.state, event))
        if target is None:
            return False  # stale UI signals or duplicate commands
        if target is RunState.PAUSING:
            self._gate.clear()
        elif target is RunState.RUNNING:
            self._gate.set()
        self.state = target
        if self._trace and event is not RunEvent.START:
            self._trace.transition(target)
        self._bus.publish(EventType.STATE, target.value)
        if self._trace and event is RunEvent.START:
            self._trace.transition(target)
        return True

    async def checkpoint(self):
        await asyncio.sleep(0)
        while self.state is RunState.PAUSING:
            deadline = self._timer.when()
            if self._timer.expired() or deadline <= self._loop.time():
                raise TimeoutError
            remaining = deadline - self._loop.time()
            self._timer.reschedule(None)
            self.transition(RunEvent.SUSPEND)
            await self._gate.wait()
            self._timer.reschedule(self._loop.time() + remaining)

    async def run(self, job, emit, *, trace=None):
        if self.state is not RunState.PENDING:
            raise RuntimeError("每个任务需要独立的运行控制器。")
        self._loop = asyncio.get_running_loop()
        self._gate = asyncio.Event()
        self._bus = as_bus(emit)
        self._trace = trace
        self.transition(RunEvent.START)
        try:
            async with asyncio.timeout(self.timeout) as self._timer:
                await self.checkpoint()
                result = await job()
                await self.checkpoint()
        except asyncio.CancelledError:
            self.transition(RunEvent.CANCEL)
            raise
        except TimeoutError:
            self.transition(RunEvent.TIMEOUT)
            raise
        except Exception:
            self.transition(RunEvent.FAIL)
            raise
        else:
            self.transition(RunEvent.HANDOFF if self.handoff else RunEvent.COMPLETE)
            return result
        finally:
            self._loop = None
