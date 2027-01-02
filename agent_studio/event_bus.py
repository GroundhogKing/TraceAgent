"""Synchronous, ordered notifications on the publishing thread. One bus per job."""

import logging
from collections.abc import Callable
from enum import StrEnum


class EventType(StrEnum):
    ARTIFACT = "artifact"
    CODE_APPROVAL = "code_approval"
    MEMORY_INDEX = "memory_index"
    SUMMARY = "summary"
    CHECKPOINT = "checkpoint"
    TRACE = "trace"
    STATE = "state"
    LOG = "log"
    TOOL_COMPLETED = "tool_completed"
    TOKEN = "token"
    RESET = "reset"


Handler = Callable[[EventType, str], None]
Unsubscribe = Callable[[], None]
logger = logging.getLogger(__name__)


class EventBus:
    """Subscribe and publish on the same loop. Bridge to other threads via signals."""

    def __init__(self):
        self._subscriptions: dict[object, tuple[EventType | None, Handler]] = {}

    def subscribe(self, kind: EventType | None, handler: Handler) -> Unsubscribe:
        """None listens to all topics. The returned unsubscribe is idempotent."""
        key = object()
        self._subscriptions[key] = (EventType(kind) if kind is not None else None, handler)

        def unsubscribe():
            self._subscriptions.pop(key, None)

        return unsubscribe

    def publish(self, kind: EventType, data: str = "") -> None:
        kind = EventType(kind)
        # Changes to subscriptions during delivery apply to the next notification.
        for topic, handler in tuple(self._subscriptions.values()):
            if topic is not None and topic != kind:
                continue
            try:
                handler(kind, data)
            except Exception as exc:  # noqa: BLE001 - isolate observers from the task and each other
                logger.error("Event handler failed (%s, %s)", kind.value, type(exc).__name__)


def as_bus(target: EventBus | Handler) -> EventBus:
    """Keep the original (kind, text) callback interface for standalone callers."""
    if isinstance(target, EventBus):
        return target
    bus = EventBus()
    bus.subscribe(
        None, lambda kind, text: target("log" if kind == EventType.TOOL_COMPLETED else kind.value, text)
    )
    return bus
