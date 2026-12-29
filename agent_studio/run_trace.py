"""Per-run timing and provider usage. No prompts, arguments or response text."""

import json
import time

from .event_bus import EventType
from .state_machine import RunState


def usage_counts(raw):
    if not isinstance(raw, dict):
        return {}
    counts = {}
    for key, alias in (
        ("input", "prompt_tokens"),
        ("output", "completion_tokens"),
        ("total", "total_tokens"),
    ):
        value = raw.get(alias, raw.get(key + "_tokens"))
        if type(value) is int and value >= 0:
            counts[key] = value
    if "input" in counts and "output" in counts:
        counts.setdefault("total", counts["input"] + counts["output"])
    return counts


class RunTrace:
    def __init__(self, bus):
        self.bus = bus
        self.steps = []
        self.context = None
        self.active = None
        self.paused = None
        self.origin = None

    def elapsed(self):
        now = self.paused if self.paused is not None else time.monotonic()
        return round((now - self.origin) * 1000, 3)

    def publish(self):
        self.bus.publish(
            EventType.TRACE,
            json.dumps(
                {
                    "elapsed": self.elapsed(),
                    "steps": self.steps,
                    **({"context": self.context} if self.context is not None else {}),
                },
                ensure_ascii=False,
            ),
        )

    def transition(self, state):
        now = time.monotonic()
        if state is RunState.RUNNING:
            if self.origin is None:
                self.origin = now
            elif self.paused is not None:
                self.origin += now - self.paused
                self.paused = None
        elif state is RunState.PAUSED:
            self.paused = now
        elif state is not RunState.PAUSING and self.active:
            self.end(state.value, publish=False)
        self.publish()

    def begin(self, kind, name):
        # Offline decisions run until the next step or the terminal transition.
        if self.active:
            self.end(publish=False)
        self.active = {"kind": kind, "name": name, "start": self.elapsed(), "status": "运行中"}
        self.steps.append(self.active)
        self.publish()

    def end(self, status="已完成", publish=True):
        self.active.update(status=status, duration=round(self.elapsed() - self.active["start"], 3))
        self.active = None
        if publish:
            self.publish()
